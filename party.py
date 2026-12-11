#!/usr/bin/env python3
"""party: third-party vendor tarball manager.

The model and usage are documented once, in HELP below (shown by --help), so
the docstring does not repeat them. Only the standard library is used, and
GitHub access goes through the gh CLI, so there is nothing to install beyond
python3 and gh.
"""

from __future__ import annotations

import bz2
import fcntl
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

try:
    import lzma
except ImportError:
    # Some source-built Pythons lack liblzma; say so instead of a traceback.
    print("error: this python3 has no lzma module (build it with liblzma)", file=sys.stderr)
    sys.exit(1)

ROOT = Path(__file__).resolve().parent
MANIFEST_PATH = ROOT / "manifest.json"
README_PATH = ROOT / "README.md"
TARBALL_DIR = ROOT / "tarball"
LOCK_PATH = ROOT / ".party.lock"
TEMP_PREFIX = ".party-tmp."
# The host is explicit so GH_HOST cannot silently point gh somewhere else.
HOST = "github.com"
REPO = "slugbyte/party"
GH_REPO = f"{HOST}/{REPO}"
SUFFIX = ".tar.xz"

# Tags must be valid git refs and look like <lib>-<version>, so names derived
# from archive URLs ("v1.3.1") and the legacy tags ("latest", dates) cannot
# pass. The version part may start with "v" (libxml2-v2.15.2).
TAG_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*-[vV]?[0-9][A-Za-z0-9_.-]*$")
RESERVED_TAGS = {"latest"}
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
# Upstream ends up in the README and release notes, so refuse characters that
# would break Markdown or a table row.
UPSTREAM_PATTERN = re.compile(r"^https://[^\s|<>`]+$")

# Source formats add accepts, mapped to a streaming opener. Only tar formats:
# recompressing keeps the tar bytes identical to upstream, which a zip -> tar
# rebuild could not. ".tar.xz" maps to None because it is stored as-is.
SOURCE_OPENERS: Dict[str, Optional[Callable[..., BinaryIO]]] = {
    ".tar.gz": gzip.open,
    ".tgz": gzip.open,
    ".tar.bz2": bz2.open,
    ".tbz2": bz2.open,
    ".tar.xz": None,
}
# Bounds, so a bad URL or a decompression bomb cannot hang or fill the disk.
DOWNLOAD_TIMEOUT_SECONDS = 60
DOWNLOAD_TOTAL_SECONDS_MAX = 600
DOWNLOAD_SIZE_BYTES_MAX = 1 << 30
DECOMPRESSED_SIZE_BYTES_MAX = 4 << 30
REDIRECTS_MAX = 5
CHUNK_SIZE_BYTES = 1 << 20
# GitHub can lag briefly after a write; re-read a bounded number of times.
REMOTE_READ_ATTEMPTS_MAX = 3
REMOTE_READ_DELAY_SECONDS = 2

# The only keys manifest.json may contain, so a typo is an error, not ignored.
MANIFEST_KEYS = {"tarballs"}
ENTRY_KEYS = {"name", "sha256", "tar_sha256", "upstream", "upstream_sha256"}

# Entry states on GitHub.
STATE_MISSING = "missing"
STATE_DRAFT = "draft"
STATE_RELEASED = "released"


class PartyError(Exception):
    pass


@dataclass(frozen=True)
class Entry:
    name: str
    # sha256 of the .tar.xz file party publishes.
    sha256: str
    # sha256 of the uncompressed tar inside, which is what matches upstream.
    tar_sha256: str
    # None means the upstream source was not recorded.
    upstream: Optional[str]
    # sha256 of the upstream file as downloaded; None if not recorded.
    upstream_sha256: Optional[str]

    @property
    def tag(self) -> str:
        return self.name[: -len(SUFFIX)]

    @property
    def local_path(self) -> Path:
        return TARBALL_DIR / self.name

    @property
    def url(self) -> str:
        return f"https://github.com/{REPO}/releases/download/{self.tag}/{self.name}"

    @property
    def digest(self) -> str:
        return f"sha256:{self.sha256}"


@dataclass(frozen=True)
class Asset:
    state: str
    digest: Optional[str]


@dataclass(frozen=True)
class Release:
    tag: str
    draft: bool
    immutable: bool
    assets: Dict[str, Asset]


# ---------------------------------------------------------------- validation


def assert_valid_name(name: str) -> None:
    if not name.endswith(SUFFIX):
        raise PartyError(f"invalid tarball name {name!r}: must end in {SUFFIX}")
    tag = name[: -len(SUFFIX)]
    if not TAG_PATTERN.match(tag):
        raise PartyError(
            f"invalid tarball name {name!r}: must look like <lib>-<version>.tar.xz "
            "(start with a letter; use add --name to choose one)"
        )
    # git ref rules the pattern above does not cover.
    if ".." in tag or tag.endswith(".") or tag.endswith(".lock"):
        raise PartyError(f"invalid tarball name {name!r}: not a valid git tag")
    if tag.lower() in RESERVED_TAGS:
        raise PartyError(f"invalid tarball name {name!r}: {tag} is a reserved legacy tag")


def assert_valid_sha256(value: str, what: str) -> None:
    if not SHA256_PATTERN.match(value):
        raise PartyError(f"{what}: invalid sha256 {value!r}")


def assert_valid_upstream(value: str, what: str) -> None:
    if not UPSTREAM_PATTERN.match(value):
        raise PartyError(f"{what}: upstream must be an https:// URL without spaces, |, <, > or backticks: {value!r}")


# ------------------------------------------------------------------- files


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(CHUNK_SIZE_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_atomic(path: Path, text: str) -> None:
    # A crash mid-write must not leave a truncated manifest or README, and a
    # failed write must not leave a temp file behind.
    file = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=TEMP_PREFIX, delete=False)
    temp_path = Path(file.name)
    try:
        with file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        # NamedTemporaryFile creates 0600; keep the file's existing mode.
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
        os.chmod(temp_path, mode)
        os.replace(temp_path, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def staging_dir(prefix: str) -> "tempfile.TemporaryDirectory[str]":
    # Inside tarball/ so the final move is a rename on the same filesystem.
    TARBALL_DIR.mkdir(exist_ok=True)
    return tempfile.TemporaryDirectory(dir=TARBALL_DIR, prefix=prefix)


class Lock:
    """Exclusive lock for commands that write, so two runs cannot interleave.

    The OS drops an flock when the process exits, so a killed run never
    leaves a stale lock.
    """

    def __enter__(self) -> "Lock":
        self.file = LOCK_PATH.open("a")
        try:
            fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.file.close()
            raise PartyError("another party command is running in this repo; wait for it to finish")
        return self

    def __exit__(self, *exception: object) -> None:
        self.file.close()


# ---------------------------------------------------------------- manifest


def reject_duplicate_keys(pairs: List[Tuple[str, object]]) -> Dict[str, object]:
    result: Dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PartyError(f"manifest.json: duplicate key {key!r}")
        result[key] = value
    return result


def optional_string(item: Dict[str, object], key: str, where: str) -> Optional[str]:
    value = item[key]
    if value is not None and not isinstance(value, str):
        raise PartyError(f"{where}: {key} must be a string or null")
    return value


def read_manifest() -> List[Entry]:
    if not MANIFEST_PATH.is_file():
        raise PartyError(f"missing {MANIFEST_PATH}")
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"), object_pairs_hook=reject_duplicate_keys)
    except json.JSONDecodeError as error:
        raise PartyError(f"manifest.json: invalid JSON: {error}") from error
    if not isinstance(data, dict) or set(data) != MANIFEST_KEYS:
        raise PartyError(f"manifest.json: expected an object with keys {sorted(MANIFEST_KEYS)}")
    if not isinstance(data["tarballs"], list):
        raise PartyError("manifest.json: tarballs must be a list")

    entries: List[Entry] = []
    for index, item in enumerate(data["tarballs"]):
        where = f"manifest.json: tarballs[{index}]"
        if not isinstance(item, dict) or set(item) != ENTRY_KEYS:
            raise PartyError(f"{where}: expected an object with keys {sorted(ENTRY_KEYS)}")
        name = item["name"]
        sha256 = item["sha256"]
        tar_sha256 = item["tar_sha256"]
        if not isinstance(name, str) or not isinstance(sha256, str) or not isinstance(tar_sha256, str):
            raise PartyError(f"{where}: name, sha256 and tar_sha256 must be strings")
        assert_valid_name(name)
        assert_valid_sha256(sha256, f"{where}: sha256")
        assert_valid_sha256(tar_sha256, f"{where}: tar_sha256")
        upstream = optional_string(item, "upstream", where)
        upstream_sha256 = optional_string(item, "upstream_sha256", where)
        if upstream is not None:
            assert_valid_upstream(upstream, where)
        if upstream_sha256 is not None:
            assert_valid_sha256(upstream_sha256, f"{where}: upstream_sha256")
            if upstream is None:
                raise PartyError(f"{where}: upstream_sha256 is set but upstream is null")
        if entries and name <= entries[-1].name:
            # Sorted and unique in one check: a duplicate is never greater.
            raise PartyError(f"{where}: {name} is a duplicate or out of order (entries must be sorted by name)")
        entries.append(Entry(name, sha256, tar_sha256, upstream, upstream_sha256))
    return entries


def write_manifest(entries: List[Entry]) -> None:
    # Keep entries sorted so diffs and the README stay stable.
    tarballs = [
        {
            "name": entry.name,
            "sha256": entry.sha256,
            "tar_sha256": entry.tar_sha256,
            "upstream": entry.upstream,
            "upstream_sha256": entry.upstream_sha256,
        }
        for entry in sorted(entries, key=lambda entry: entry.name)
    ]
    write_atomic(MANIFEST_PATH, json.dumps({"tarballs": tarballs}, indent=2) + "\n")


def find_entry(entries: List[Entry], name: str) -> Optional[Entry]:
    for entry in entries:
        if entry.name == name:
            return entry
    return None


def check_local(entry: Entry) -> None:
    """Local copies are optional, but a present copy must match the manifest."""
    if not entry.local_path.is_file():
        return
    actual = sha256_of(entry.local_path)
    if actual != entry.sha256:
        raise PartyError(
            f"{entry.name}: local sha256 {actual} does not match manifest {entry.sha256}. "
            f"If it is released, delete tarball/{entry.name} and run ./party.py pull; otherwise ask the user."
        )


# ------------------------------------------------------------------ GitHub


def run_gh(args: List[str]) -> subprocess.CompletedProcess:
    # No stdin, so gh can never block on a prompt when run by scripts or agents.
    return subprocess.run(
        ["gh", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def run_gh_checked(args: List[str]) -> str:
    result = run_gh(args)
    if result.returncode != 0:
        label = "api" if args[0] == "api" else " ".join(args[:2])
        raise PartyError(f"gh {label} failed: {result.stderr.strip()}")
    return result.stdout


def require_gh() -> None:
    if shutil.which("gh") is None:
        raise PartyError("gh is required (https://cli.github.com/)")


def json_field(value: object, key: str, kind: type, where: str) -> object:
    if not isinstance(value, dict) or key not in value or not isinstance(value[key], kind):
        raise PartyError(f"unexpected GitHub API response: {where}.{key} missing or not {kind.__name__}")
    return value[key]


def fetch_releases() -> Dict[str, Release]:
    """Every release of the repo by tag, drafts included, in one listing.

    Listing (instead of looking up each tag) means any failure is an error,
    never a "not found" that would look like an unreleased entry.
    """
    output = run_gh_checked(
        ["api", "--hostname", HOST, "--paginate", "--slurp", f"repos/{REPO}/releases?per_page=100"]
    )
    try:
        pages = json.loads(output)
    except json.JSONDecodeError as error:
        raise PartyError(f"unexpected GitHub API response: {error}") from error
    if not isinstance(pages, list):
        raise PartyError("unexpected GitHub API response: expected a list of pages")

    releases: Dict[str, Release] = {}
    for page in pages:
        if not isinstance(page, list):
            raise PartyError("unexpected GitHub API response: expected a list of releases")
        for item in page:
            tag = json_field(item, "tag_name", str, "release")
            draft = json_field(item, "draft", bool, tag)
            assets: Dict[str, Asset] = {}
            for asset in json_field(item, "assets", list, tag):
                asset_name = json_field(asset, "name", str, f"{tag}.assets[]")
                state = json_field(asset, "state", str, f"{tag}.{asset_name}")
                digest = asset.get("digest")
                assets[asset_name] = Asset(state, digest if isinstance(digest, str) and digest else None)
            if tag in releases:
                raise PartyError(f"more than one release uses tag {tag} (a leftover draft?); ask the user to resolve it")
            releases[tag] = Release(tag, draft, item.get("immutable") is True, assets)
    return releases


def entry_state(entry: Entry, releases: Dict[str, Release]) -> str:
    """Return STATE_MISSING, STATE_DRAFT or STATE_RELEASED, or raise.

    A published release is immutable, so anything wrong with one cannot be
    repaired by party: it is an error to report, never something to redo.
    """
    release = releases.get(entry.tag)
    if release is None:
        return STATE_MISSING
    if release.draft:
        return STATE_DRAFT
    asset = release.assets.get(entry.name)
    if asset is None:
        raise PartyError(f"{entry.tag}: published release has no {entry.name}; ask the user")
    if asset.state != "uploaded":
        raise PartyError(f"{entry.tag}: published asset is in state {asset.state!r}; ask the user")
    if asset.digest != entry.digest:
        raise PartyError(f"{entry.name}: remote {asset.digest} does not match manifest {entry.digest}; ask the user")
    if not release.immutable:
        raise PartyError(f"{entry.tag}: release is not immutable (repo setting off?); ask the user")
    return STATE_RELEASED


def wait_for_release(entry: Entry, accept: Callable[[Optional[Release]], bool], expected: str) -> None:
    for attempt in range(REMOTE_READ_ATTEMPTS_MAX):
        if attempt > 0:
            time.sleep(REMOTE_READ_DELAY_SECONDS)
        if accept(fetch_releases().get(entry.tag)):
            return
    raise PartyError(f"{entry.tag}: GitHub did not show {expected} after {REMOTE_READ_ATTEMPTS_MAX} reads; rerun release")


def draft_has_asset(entry: Entry, release: Optional[Release]) -> bool:
    if release is None or not release.draft:
        return False
    asset = release.assets.get(entry.name)
    return asset is not None and asset.state == "uploaded" and asset.digest == entry.digest


# --------------------------------------------------------------------- add


class HttpsOnlyRedirectHandler(HTTPRedirectHandler):
    # A redirect to plain http would let a network attacker swap the file.
    max_redirections = REDIRECTS_MAX

    def redirect_request(self, request, fp, code, message, headers, new_url):  # type: ignore[no-untyped-def]
        if urlparse(new_url).scheme.lower() != "https":
            raise PartyError(f"refusing redirect to non-https URL: {new_url}")
        return super().redirect_request(request, fp, code, message, headers, new_url)


def is_url(text: str) -> bool:
    return "://" in text


def download(url: str, destination: Path) -> None:
    if urlparse(url).scheme.lower() != "https":
        raise PartyError(f"only https:// downloads are allowed: {url}")
    opener = build_opener(HttpsOnlyRedirectHandler())
    # Generic User-Agent: some mirrors reject Python's default one.
    request = Request(url, headers={"User-Agent": "party-vendor-fetch"})
    deadline = time.monotonic() + DOWNLOAD_TOTAL_SECONDS_MAX
    received = 0
    try:
        with opener.open(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response, destination.open("wb") as file:
            length_header = response.headers.get("Content-Length")
            while True:
                chunk = response.read(CHUNK_SIZE_BYTES)
                if not chunk:
                    break
                received += len(chunk)
                if received > DOWNLOAD_SIZE_BYTES_MAX:
                    raise PartyError(f"download exceeds {DOWNLOAD_SIZE_BYTES_MAX} bytes: {url}")
                if time.monotonic() > deadline:
                    raise PartyError(f"download took longer than {DOWNLOAD_TOTAL_SECONDS_MAX}s: {url}")
                file.write(chunk)
            final_url = response.geturl()
    except OSError as error:
        # URLError, HTTPError and timeouts are all OSError subclasses.
        raise PartyError(f"download failed: {url}: {error}") from error
    # http.client returns a short body without error when the server closes
    # early, so a cut-off download is only visible through Content-Length.
    if length_header is not None and length_header.isdigit() and int(length_header) != received:
        raise PartyError(f"download cut off: got {received} of {length_header} bytes: {url}")
    if final_url != url:
        # Host only: mirror URLs often carry short-lived signed tokens.
        print(f"redirected to {urlparse(final_url).netloc}")
    print(f"downloaded {received} bytes")


class HashingReader:
    """Wrap a decompressed stream: hash it, and cap how much it may produce."""

    def __init__(self, inner: BinaryIO) -> None:
        self.inner = inner
        self.digest = hashlib.sha256()
        self.size_bytes = 0

    def read(self, size: int = -1) -> bytes:
        data = self.inner.read(size if size >= 0 else CHUNK_SIZE_BYTES)
        self.size_bytes += len(data)
        if self.size_bytes > DECOMPRESSED_SIZE_BYTES_MAX:
            raise PartyError(f"decompressed size exceeds {DECOMPRESSED_SIZE_BYTES_MAX} bytes")
        self.digest.update(data)
        return data

    def drain(self) -> None:
        # Bounded by DECOMPRESSED_SIZE_BYTES_MAX through read().
        while self.read(CHUNK_SIZE_BYTES):
            pass


DECOMPRESS_ERRORS = (OSError, EOFError, lzma.LZMAError, zlib.error, tarfile.TarError)


def prepare_tarball(source: Path, opener: Optional[Callable[..., BinaryIO]], prepared: Path) -> str:
    """Write a verified .tar.xz to prepared and return the sha256 of its tar.

    Every source is fully decompressed and read as a tar stream (entries are
    listed, nothing is extracted), so a truncated download, an HTML error
    page or a non-tar payload fails here instead of being published.
    """
    source_tar_sha256: Optional[str] = None
    try:
        if opener is None:
            shutil.copyfile(source, prepared)
        else:
            with opener(source, "rb") as input_file, lzma.open(prepared, "wb", preset=9) as output_file:
                reader = HashingReader(input_file)
                for chunk in iter(lambda: reader.read(CHUNK_SIZE_BYTES), b""):
                    output_file.write(chunk)
                source_tar_sha256 = reader.digest.hexdigest()

        with lzma.open(prepared, "rb") as xz_file:
            reader = HashingReader(xz_file)
            member_count = 0
            with tarfile.open(fileobj=reader, mode="r|") as tar:  # type: ignore[call-overload]
                for _ in tar:
                    member_count += 1
            # Hash any padding after the end-of-archive marker too.
            reader.drain()
    except DECOMPRESS_ERRORS as error:
        raise PartyError(f"{source.name} is not a valid tarball: {error}") from error
    if member_count == 0:
        raise PartyError(f"{source.name} is an empty tar")
    tar_sha256 = reader.digest.hexdigest()
    # Reading the result back proves recompression kept the tar identical.
    if source_tar_sha256 is not None and source_tar_sha256 != tar_sha256:
        raise PartyError(f"{prepared.name}: recompressed tar differs from source")
    return tar_sha256


def split_source_name(source_name: str) -> Tuple[str, Optional[Callable[..., BinaryIO]]]:
    """Return the default stored name and the opener for a source filename."""
    lowered = source_name.lower()
    for suffix, opener in SOURCE_OPENERS.items():
        if lowered.endswith(suffix):
            return source_name[: -len(suffix)] + SUFFIX, opener
    supported = " ".join(SOURCE_OPENERS)
    raise PartyError(f"unsupported source format: {source_name} (supported: {supported})")


def command_add(source_text: str, upstream_text: Optional[str], name_override: Optional[str], expected_sha256: Optional[str]) -> None:
    from_url = is_url(source_text)
    if from_url:
        # Lowercase the scheme only, so "HTTPS://" is accepted and recorded uniformly.
        scheme, _, rest = source_text.partition("://")
        source_text = f"{scheme.lower()}://{rest}"
        if upstream_text is not None:
            raise PartyError("add <url> takes no upstream argument; the URL is the upstream")
        upstream: Optional[str] = source_text
    else:
        if upstream_text is None:
            raise PartyError("add <file> needs an upstream: add <file> <https-url|->")
        # "-" records an unknown upstream as null.
        upstream = None if upstream_text == "-" else upstream_text
    if upstream is not None:
        assert_valid_upstream(upstream, "add")
    if expected_sha256 is not None:
        assert_valid_sha256(expected_sha256, "--sha256")

    source_name = Path(unquote(urlparse(source_text).path)).name if from_url else Path(source_text).name
    default_name, opener = split_source_name(source_name)
    if name_override is None:
        name = default_name
    else:
        name = name_override if name_override.endswith(SUFFIX) else name_override + SUFFIX
    assert_valid_name(name)

    with Lock():
        # Check before downloading, so a duplicate costs no network.
        entries = read_manifest()
        if find_entry(entries, name) is not None:
            raise PartyError(f"{name} is already in manifest.json; bump the version in the filename instead")
        stored = TARBALL_DIR / name

        with staging_dir(".add.") as staging_text:
            staging = Path(staging_text)
            if from_url:
                source = staging / "source"
                download(source_text, source)
            else:
                source = Path(source_text).resolve()
                if not source.is_file():
                    raise PartyError(f"no such file: {source_text}")
            source_sha256 = sha256_of(source)
            if expected_sha256 is not None and source_sha256 != expected_sha256:
                raise PartyError(f"{source_name}: sha256 {source_sha256} does not match --sha256 {expected_sha256}")

            prepared = staging / "prepared.tar.xz"
            tar_sha256 = prepare_tarball(source, opener, prepared)
            sha256 = sha256_of(prepared)
            if opener is not None:
                print(f"converted {source_name} -> {name}")

            if stored.exists() and sha256_of(stored) != sha256:
                # A leftover from an earlier failed add; never overwrite it silently.
                raise PartyError(f"tarball/{name} already exists with different contents; delete it if it is a leftover, then rerun")
            os.replace(prepared, stored)

        entries.append(Entry(name, sha256, tar_sha256, upstream, source_sha256 if upstream is not None else None))
        entries.sort(key=lambda entry: entry.name)
        write_manifest(entries)
        write_readme(entries)
    print(f"added {name}")
    print("next: ./party.py check, commit manifest.json and README.md, push, then ./party.py release")


# -------------------------------------------------------------------- drop


def command_drop(name_text: str) -> None:
    require_gh()
    name = name_text if name_text.endswith(SUFFIX) else name_text + SUFFIX
    with Lock():
        entries = read_manifest()
        entry = find_entry(entries, name)
        if entry is None:
            raise PartyError(f"{name} is not in manifest.json")
        state = entry_state(entry, fetch_releases())
        if state == STATE_RELEASED:
            raise PartyError(f"{name} is released and immutable; released entries are never dropped")
        if state == STATE_DRAFT:
            raise PartyError(f"{entry.tag} has a draft release on GitHub; ask the user to delete or finish it first")
        entries.remove(entry)
        write_manifest(entries)
        write_readme(entries)
        entry.local_path.unlink(missing_ok=True)
    print(f"dropped {name}")


# --------------------------------------------------------- list check pull


def command_check() -> None:
    require_gh()
    releases = fetch_releases()
    pending = 0
    for entry in read_manifest():
        check_local(entry)
        state = entry_state(entry, releases)
        if state == STATE_MISSING:
            print(f"[ ] {entry.name} (not released)")
            pending += 1
        elif state == STATE_DRAFT:
            print(f"[ ] {entry.name} (draft; run ./party.py release to finish it)")
            pending += 1
        else:
            print(f"[x] {entry.name}")
    print(f"{pending} pending")


def command_list() -> None:
    # Same checks as check, so a listed URL is known to serve the manifest's
    # bytes. stdout gets only released entries ("<url> sha256:<hex>"), so it
    # can be piped without 404 URLs; unreleased entries warn on stderr.
    require_gh()
    releases = fetch_releases()
    unreleased = 0
    for entry in read_manifest():
        check_local(entry)
        if entry_state(entry, releases) != STATE_RELEASED:
            print(f"warning: {entry.name} is not released (run ./party.py release)", file=sys.stderr)
            unreleased += 1
            continue
        print(f"{entry.url} {entry.digest}")
    if unreleased > 0:
        print(f"warning: {unreleased} of the manifest entries are not released", file=sys.stderr)


def command_pull() -> None:
    require_gh()
    with Lock():
        releases = fetch_releases()
        pulled = 0
        for entry in read_manifest():
            check_local(entry)
            if entry.local_path.is_file():
                continue
            if entry_state(entry, releases) != STATE_RELEASED:
                print(f"[ ] {entry.name} (not released, skipped)")
                continue
            # Download beside the store and verify before moving in, so a bad
            # or partial download never lands in tarball/.
            with staging_dir(".pull.") as staging_text:
                staging = Path(staging_text)
                run_gh_checked(
                    ["release", "download", entry.tag, "--repo", GH_REPO, "--pattern", entry.name, "--dir", str(staging)]
                )
                downloaded = staging / entry.name
                if not downloaded.is_file():
                    raise PartyError(f"gh release download {entry.tag} produced no {entry.name}")
                actual = sha256_of(downloaded)
                if actual != entry.sha256:
                    raise PartyError(f"{entry.name}: downloaded sha256 {actual} does not match manifest {entry.sha256}")
                os.replace(downloaded, entry.local_path)
            print(f"[x] {entry.name}")
            pulled += 1
    print(f"{pulled} pulled")


# ----------------------------------------------------------------- release


def git(args: List[str]) -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), *args], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", check=False
    )
    if result.returncode != 0:
        raise PartyError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def pushed_head() -> str:
    """Return HEAD's sha, requiring the manifest committed and HEAD pushed.

    Each tag is created at this commit, so the tag always points at a
    commit whose manifest.json lists the tarball.
    """
    if git(["status", "--porcelain", "--", "manifest.json", "README.md"]):
        raise PartyError("manifest.json or README.md has uncommitted changes; commit and push them first")
    head = git(["rev-parse", "HEAD"])
    if git(["rev-parse", "@{upstream}"]) != head:
        raise PartyError("HEAD is not pushed (or is behind its upstream); push first")
    return head


def release_notes(entry: Entry) -> str:
    upstream = entry.upstream if entry.upstream is not None else "unknown"
    lines = [
        f"upstream: {upstream}",
        f"upstream sha256: {entry.upstream_sha256 or 'unknown'}",
        f"tar sha256: {entry.tar_sha256}",
        f"file sha256: {entry.sha256}",
    ]
    return "\n\n".join(lines) + "\n"


def release_one(entry: Entry, release: Optional[Release], target: str) -> None:
    """Create or finish one release: draft, upload, verify, then publish.

    Nothing is public until the digest is verified on the draft, and a
    published release is immutable, so a mistake can only be fixed while it
    is still a draft.
    """
    with staging_dir(".release.") as staging_text:
        # Upload a private copy, verified now, so a file changed in tarball/
        # after the pre-check can never be what gets uploaded.
        staged = Path(staging_text) / entry.name
        shutil.copyfile(entry.local_path, staged)
        if sha256_of(staged) != entry.sha256:
            raise PartyError(f"{entry.name}: tarball/ copy changed during release; nothing was uploaded for it")

        if release is None:
            print(f"creating draft {entry.tag}")
            run_gh_checked(
                [
                    "release", "create", entry.tag,
                    "--repo", GH_REPO,
                    "--draft",
                    "--latest=false",
                    "--target", target,
                    "--title", entry.tag,
                    "--notes", release_notes(entry),
                ]
            )
            wait_for_release(entry, lambda found: found is not None and found.draft, "the draft")
            release = fetch_releases().get(entry.tag)

        if not draft_has_asset(entry, release):
            # Replacing an asset is only safe on a draft: nobody can have
            # downloaded it yet. entry_state already refused published ones.
            assert release is not None and release.draft, "upload target must be a draft"
            print(f"uploading {entry.name}")
            run_gh_checked(["release", "upload", entry.tag, str(staged), "--repo", GH_REPO, "--clobber"])
            wait_for_release(entry, lambda found: draft_has_asset(entry, found), f"a verified {entry.name} on the draft")

    print(f"publishing {entry.tag}")
    run_gh_checked(["release", "edit", entry.tag, "--repo", GH_REPO, "--draft=false", "--latest=false"])

    def published(found: Optional[Release]) -> bool:
        # No raising here: GitHub may need a moment to show the final state,
        # so a not-yet-right answer is retried, not reported.
        if found is None or found.draft or not found.immutable:
            return False
        asset = found.assets.get(entry.name)
        return asset is not None and asset.state == "uploaded" and asset.digest == entry.digest

    wait_for_release(entry, published, "the published, immutable release")
    print(f"[x] {entry.name}")


def command_release() -> None:
    require_gh()
    with Lock():
        entries = read_manifest()
        releases = fetch_releases()
        # Verify everything before touching GitHub, so a problem found late in
        # the list cannot leave earlier entries half done.
        pending: List[Tuple[Entry, Optional[Release]]] = []
        for entry in entries:
            check_local(entry)
            if entry_state(entry, releases) == STATE_RELEASED:
                continue
            if not entry.local_path.is_file():
                raise PartyError(
                    f"{entry.name} is not released and tarball/{entry.name} is missing. Put the original file "
                    f"there (its sha256 must match the manifest), or ./party.py drop it and add it again."
                )
            pending.append((entry, releases.get(entry.tag)))
        if not pending:
            print("nothing to release")
            return
        target = pushed_head()
        for entry, release in pending:
            release_one(entry, release, target)
    print(f"{len(pending)} released")


# ------------------------------------------------------------------ readme


def write_readme(entries: List[Entry]) -> None:
    rows = "\n".join(
        f"| [{entry.name}]({entry.url}) | `{entry.sha256}` | "
        + (f"`{entry.upstream}`" if entry.upstream is not None else "unknown")
        + " |"
        for entry in sorted(entries, key=lambda entry: entry.name)
    )
    text = f"""\
# party

Vendored C source tarballs, published as immutable GitHub releases.
Generated from `manifest.json` by `./party.py`. Do not edit by hand.

## Using a tarball

Each tarball has its own release. In the project that needs it:

```sh
zig fetch --save=<dep_name> https://github.com/{REPO}/releases/download/zlib-1.3.1/zlib-1.3.1.tar.xz
```

That writes `.url` and `.hash` into `build.zig.zon`. The sha256 below is
the hash of the `.tar.xz` file itself, for checking a download. It is not
the Zig `.hash`.

Releases are immutable, so a URL always serves the same bytes.

Migrating from the old `latest/` or dated URLs: change the URL only. The
files are identical, so the `.hash` in `build.zig.zon` stays the same.

## Tarballs

| File | File sha256 (not the Zig .hash) | Upstream |
| --- | --- | --- |
{rows}

## Maintaining

Run `./party.py --help`.
"""
    write_atomic(README_PATH, text)


def command_readme() -> None:
    with Lock():
        write_readme(read_manifest())
    print("wrote README.md")


# -------------------------------------------------------------------- main


HELP = """\
Usage: ./party.py <command> [args]
  party (third-party vendor tarball manager): publishes the C source tarballs
  that other projects vendor, as immutable GitHub releases on slugbyte/party.
  Consumers put a release URL in build.zig.zon and pin it with zig's .hash.

  party never prompts and never reads stdin, so it is safe to run from scripts
  and agents. On success it exits 0; on any error it exits 1 (130 on Ctrl-C)
  with the reason on stderr. It never commits, pushes, deletes a release, or
  changes a published one.

  How it works:
    manifest.json is the source of truth (in git), sorted by name:
      {"tarballs": [{
        "name": "zlib-1.3.1.tar.xz",      <lib>-<version>.tar.xz
        "sha256": "<hex>",                the .tar.xz file party publishes
        "tar_sha256": "<hex>",            the tar inside; matches upstream's
        "upstream": "https://...",        where it came from, or null
        "upstream_sha256": "<hex>"}]}     upstream file as downloaded, or null
    Only add and drop write it. Any other key, a bad hash, an http URL, or
    an unsorted or duplicate name is an error for every command.
    Each entry gets its own release, tagged with the name minus .tar.xz:
      zlib-1.3.1.tar.xz -> https://github.com/slugbyte/party/releases/download/zlib-1.3.1/zlib-1.3.1.tar.xz
    The repo has GitHub immutable releases on: once published, a release's
    file and tag can never change or be deleted. New content always gets a
    new name (bump the version). Old entries stay, because projects pin them.
    release publishes in steps so mistakes are caught while still fixable:
    create a draft, upload, verify GitHub's sha256 of the upload, then
    publish. A draft is not public and counts as not released.
    Every command that reads GitHub checks each published release: its file
    is uploaded, its sha256 matches the manifest, and it is immutable.
    Anything wrong is an error; report it to the user, never "fix" it by
    editing the manifest.
    tarball/ holds local copies. It is gitignored, safe to delete, and
    refilled by pull. README.md is generated from manifest.json.
    The "latest" and dated (2026-03-04, 2026-03-05) releases are from an old
    flow. They are frozen: never modify or delete them.

  Tarball format:
    <lib>-<version>.tar.xz, where the name starts with a letter and the
    version with a digit or v+digit. The name comes from the source file
    (libwebp-1.6.0.tar.gz -> libwebp-1.6.0.tar.xz) unless --name is given.
    add accepts .tar.gz .tgz .tar.bz2 .tbz2 .tar.xz (any case) and rejects
    .zip. Everything is fully decompressed and read as a tar (entries are
    listed, never extracted), so truncated files, error pages and non-tar
    data are refused. .tar.xz is stored as-is; other formats are recompressed
    and checked to contain the same tar bytes. The .tar.xz bytes depend on
    the compressor, so tar_sha256 is what proves a match with upstream.

  Commands:
    ./party.py add <https-url> [--name <lib-version>] [--sha256 <hex>]
    ./party.py add <file> <https-url|-> [--name <lib-version>] [--sha256 <hex>]
                            Download the URL (https only, https redirects only)
                            or take a local file, check and convert it, put it
                            in tarball/, add its manifest entry, regenerate
                            README.md. The URL, or the second argument, is
                            recorded as upstream; "-" records null.
                            --sha256 fails unless the downloaded or given file
                            has that sha256 (use upstream's published one).
                            Refuses a name already in the manifest (checked
                            before downloading). Local only otherwise.
    ./party.py drop <name>  Remove an entry that is not on GitHub at all, and
                            its tarball/ copy. Refuses released entries and
                            entries with a draft. The undo for a bad add.
    ./party.py list         Run the checks, then print "<release url>
                            sha256:<hex>" on stdout for each released entry.
                            Unreleased entries get a warning on stderr instead.
                            Read-only.
    ./party.py check        Show [x] released or [ ] pending (not released, or
                            a draft) for each entry. Read-only.
    ./party.py pull         Download released tarballs missing from tarball/,
                            verifying each sha256 before moving it in.
    ./party.py release      PUBLISHES to GitHub. Needs manifest.json and
                            README.md committed and HEAD pushed; each tag is
                            created at HEAD. Checks every entry first and
                            touches nothing if any check fails. Then, for each
                            pending entry: draft, upload, verify, publish.
                            Safe to rerun: released entries are skipped and
                            drafts are finished.
    ./party.py readme       Regenerate README.md from manifest.json.
    ./party.py --help       Show this help.
  add, drop, pull, release and readme take a lock; a second one running in
  the same repo fails right away.

  Adding a library:
    ./party.py add https://example.org/libfoo-1.2.3.tar.gz --sha256 <hex>
    ./party.py check                                      libfoo-1.2.3 shows [ ]
    git add manifest.json README.md && git commit && git push
    ./party.py release                                    ask the user first
    zig fetch --save <url>                                in the consuming project

  Agents: read AGENTS.md for the rules and for recovery steps.

  Needs: python3 (3.9+), gh (authenticated: gh auth status), git.
"""

# Command name -> allowed positional argument counts, and allowed flags.
COMMANDS: Dict[str, Tuple[Tuple[int, ...], Tuple[str, ...]]] = {
    "add": ((1, 2), ("--name", "--sha256")),
    "drop": ((1,), ()),
    "list": ((0,), ()),
    "check": ((0,), ()),
    "pull": ((0,), ()),
    "release": ((0,), ()),
    "readme": ((0,), ()),
}


def usage_error(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    print("run ./party.py --help for usage", file=sys.stderr)
    return 1


def main(argv: Optional[List[str]] = None) -> int:
    # Line-buffer stdout so progress and errors interleave correctly when piped.
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    args = sys.argv[1:] if argv is None else argv
    if not args:
        return usage_error("missing command")
    if args[0] in ("-h", "--help", "help"):
        print(HELP, end="")
        return 0

    command, rest = args[0], args[1:]
    if command not in COMMANDS:
        return usage_error(f"unknown command: {command}")
    allowed_counts, allowed_flags = COMMANDS[command]
    positionals: List[str] = []
    flags: Dict[str, str] = {}
    index = 0
    while index < len(rest):
        arg = rest[index]
        if arg.startswith("--"):
            if arg not in allowed_flags:
                return usage_error(f"{command} does not take {arg}")
            if index + 1 >= len(rest):
                return usage_error(f"{arg} needs a value")
            if arg in flags:
                return usage_error(f"{arg} given twice")
            flags[arg] = rest[index + 1]
            index += 2
        else:
            positionals.append(arg)
            index += 1
    if len(positionals) not in allowed_counts:
        allowed = " or ".join(str(count) for count in allowed_counts)
        return usage_error(f"{command} takes {allowed} argument(s), got {len(positionals)}")

    try:
        if command == "add":
            command_add(
                positionals[0],
                positionals[1] if len(positionals) == 2 else None,
                flags.get("--name"),
                flags.get("--sha256"),
            )
        elif command == "drop":
            command_drop(positionals[0])
        elif command == "list":
            command_list()
        elif command == "check":
            command_check()
        elif command == "pull":
            command_pull()
        elif command == "release":
            command_release()
        elif command == "readme":
            command_readme()
        else:
            raise AssertionError(f"unhandled command {command}")
    except PartyError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        # Disk full, permissions, and similar: report, never a traceback.
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
