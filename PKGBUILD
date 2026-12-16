# Maintainer: Aakash <https://github.com/Aak4shz/Personal_ClipForge>

pkgname=personal-clipforge
pkgver=1.0.0
pkgrel=1
pkgdesc="Offline CLI that splits local videos into verified 10-second WebM clips under a hard 4 MiB cap"
arch=('any')
url="https://github.com/Aak4shz/Personal_ClipForge"
license=('GPL-3.0-only')
conflicts=('clipforge')
depends=(
    'ffmpeg'
    'python'
    'python-psutil'
    'python-pydantic'
    'python-rich'
    'python-typer'
    'python-yaml'
)
makedepends=(
    'python-build'
    'python-installer'
    'python-setuptools'
    'python-wheel'
)
optdepends=(
    'vmaf: optional VMAF perceptual quality metric support'
)
source=("$pkgname-$pkgver.tar.gz::https://codeload.github.com/Aak4shz/Personal_ClipForge/tar.gz/refs/tags/v$pkgver")
sha256sums=('41c8737006bc4b53fa4c338334132f5d0956e9b74e8871e5849c3b94be49d0ba')

build() {
    cd "Personal_ClipForge-$pkgver"
    python -m build --wheel --no-isolation
}

package() {
    cd "Personal_ClipForge-$pkgver"
    python -m installer --destdir="$pkgdir" dist/*.whl
    install -Dm644 docs/clipforge.1 "$pkgdir/usr/share/man/man1/clipforge.1"
    install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"

    local _site
    _site="$(python -c 'import site; print(site.getsitepackages()[0])')"
    install -d \
        "$pkgdir/usr/share/bash-completion/completions" \
        "$pkgdir/usr/share/zsh/site-functions"
    PYTHONPATH="$pkgdir$_site" _TYPER_COMPLETE_TEST_DISABLE_SHELL_DETECTION=1 \
        "$pkgdir/usr/bin/clipforge" --show-completion bash \
        > "$pkgdir/usr/share/bash-completion/completions/clipforge"
    PYTHONPATH="$pkgdir$_site" _TYPER_COMPLETE_TEST_DISABLE_SHELL_DETECTION=1 \
        "$pkgdir/usr/bin/clipforge" --show-completion zsh \
        > "$pkgdir/usr/share/zsh/site-functions/_clipforge"
    chmod 644 \
        "$pkgdir/usr/share/bash-completion/completions/clipforge" \
        "$pkgdir/usr/share/zsh/site-functions/_clipforge"
}
