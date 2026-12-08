# Maintainer: Aakash <https://github.com/Aak4shz/Personal_ClipForge>

pkgname=clipforge
pkgver=1.0.0
pkgrel=1
pkgdesc="Offline CLI that splits local videos into verified 10-second WebM clips under a hard 4 MiB cap"
arch=('any')
url="https://github.com/Aak4shz/Personal_ClipForge"
license=('GPL-3.0-only')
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
_commit=400c09dae3732d60d744a1f86d3e3de22d237587
source=("$pkgname-$pkgver-$_commit.tar.gz::https://codeload.github.com/Aak4shz/Personal_ClipForge/tar.gz/$_commit")
sha256sums=('ea57ada1003007ea1228743f62f34fdbb120965e33953cc136df79752ba9c53e')

build() {
    cd "Personal_ClipForge-$_commit"
    python -m build --wheel --no-isolation
}

package() {
    cd "Personal_ClipForge-$_commit"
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
