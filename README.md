# party

Vendored C source tarballs, published as immutable GitHub releases.
Generated from `manifest.json` by `./party.py`. Do not edit by hand.

## Using a tarball

Each tarball has its own release. In the project that needs it:

```sh
zig fetch --save=<dep_name> https://github.com/slugbyte/party/releases/download/zlib-1.3.1/zlib-1.3.1.tar.xz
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
| [fontconfig-2.17.1.tar.xz](https://github.com/slugbyte/party/releases/download/fontconfig-2.17.1/fontconfig-2.17.1.tar.xz) | `9f5cae93f4fffc1fbc05ae99cdfc708cd60dfd6612ffc0512827025c026fa541` | `https://gitlab.freedesktop.org/api/v4/projects/890/packages/generic/fontconfig/2.17.1/fontconfig-2.17.1.tar.xz` |
| [freetype-2.14.1.tar.xz](https://github.com/slugbyte/party/releases/download/freetype-2.14.1/freetype-2.14.1.tar.xz) | `32427e8c471ac095853212a37aef816c60b42052d4d9e48230bab3bdf2936ccc` | `https://downloads.sourceforge.net/project/freetype/freetype2/2.14.1/freetype-2.14.1.tar.xz` |
| [giflib-6.1.3.tar.xz](https://github.com/slugbyte/party/releases/download/giflib-6.1.3/giflib-6.1.3.tar.xz) | `0f7f4cc2bfaae59204622a8c1e6ea43804a0d390432f74f1c3ec689986f7be1d` | `https://downloads.sourceforge.net/project/giflib/giflib-6.x/giflib-6.1.3.tar.gz` |
| [glad-2.0.8.tar.xz](https://github.com/slugbyte/party/releases/download/glad-2.0.8/glad-2.0.8.tar.xz) | `896557d5730c229d503b2a076fd526897e542e025269cb221a0150e3d903d399` | unknown |
| [harfbuzz-12.3.2.tar.xz](https://github.com/slugbyte/party/releases/download/harfbuzz-12.3.2/harfbuzz-12.3.2.tar.xz) | `6f6db164359a2da5a84ef826615b448b33e6306067ad829d85d5b0bf936f1bb8` | `https://github.com/harfbuzz/harfbuzz/releases/download/12.3.2/harfbuzz-12.3.2.tar.xz` |
| [libjpeg-turbo-3.2.1.tar.xz](https://github.com/slugbyte/party/releases/download/libjpeg-turbo-3.2.1/libjpeg-turbo-3.2.1.tar.xz) | `7a5233443acfcc7b5ee1788a07e77f86e7bb6243de8c83f7561f99efed11b676` | `https://github.com/libjpeg-turbo/libjpeg-turbo/releases/download/3.2.1/libjpeg-turbo-3.2.1.tar.gz` |
| [libpng-1.6.55.tar.xz](https://github.com/slugbyte/party/releases/download/libpng-1.6.55/libpng-1.6.55.tar.xz) | `d925722864837ad5ae2a82070d4b2e0603dc72af44bd457c3962298258b8e82d` | `https://downloads.sourceforge.net/project/libpng/libpng16/1.6.55/libpng-1.6.55.tar.xz` |
| [libpng-1.6.59.tar.xz](https://github.com/slugbyte/party/releases/download/libpng-1.6.59/libpng-1.6.59.tar.xz) | `d80dd2a38a37f803cb9b6ac7b14bd6e74ddc3b654780a8380bdf93523fdb4389` | `https://downloads.sourceforge.net/project/libpng/libpng16/1.6.59/libpng-1.6.59.tar.xz` |
| [libunibreak-6.1.tar.xz](https://github.com/slugbyte/party/releases/download/libunibreak-6.1/libunibreak-6.1.tar.xz) | `ed9fd93167840025b3307b8942ce7c05b956646cb1baae3b37842b6f8a2b6e76` | `https://github.com/adah1972/libunibreak/releases/download/libunibreak_6_1/libunibreak-6.1.tar.gz` |
| [libwebp-1.6.0.tar.xz](https://github.com/slugbyte/party/releases/download/libwebp-1.6.0/libwebp-1.6.0.tar.xz) | `8ce59726a4aaec63a9c2c3bd643f142ea5d04fbdc94603942e367e40d161a9aa` | `https://storage.googleapis.com/downloads.webmproject.org/releases/webp/libwebp-1.6.0.tar.gz` |
| [libxml2-v2.15.2.tar.xz](https://github.com/slugbyte/party/releases/download/libxml2-v2.15.2/libxml2-v2.15.2.tar.xz) | `dba9e1fff828278bd7ee879e5e36567c0bd537309da113593b69009c16865880` | `https://gitlab.gnome.org/GNOME/libxml2/-/archive/v2.15.2/libxml2-v2.15.2.tar.gz` |
| [stb_image-2.29.tar.xz](https://github.com/slugbyte/party/releases/download/stb_image-2.29/stb_image-2.29.tar.xz) | `de97c271fec34334d9513b5fa9ccc2558f05632804f6c183a954fe985215b706` | unknown |
| [zlib-1.3.1.tar.xz](https://github.com/slugbyte/party/releases/download/zlib-1.3.1/zlib-1.3.1.tar.xz) | `38ef96b8dfe510d42707d9c781877914792541133e1870841463bfa73f883e32` | `https://github.com/madler/zlib/releases/download/v1.3.1/zlib-1.3.1.tar.xz` |

## Maintaining

Run `./party.py --help`.
