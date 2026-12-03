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
    'python>=3.11'
    'python-psutil>=7.2.2'
    'python-pydantic>=2.14.2'
    'python-rich>=15.0.0'
    'python-typer>=0.29.1'
    'python-yaml>=6.0.3'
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

check() {
    cd "Personal_ClipForge-$pkgver"
    local _wheel=(dist/*.whl)
    PYTHONPATH="$PWD/${_wheel[0]}" python -c 'from clipforge.cli.main import run; run()' --version
}

package() {
    cd "Personal_ClipForge-$pkgver"
    python -m installer --destdir="$pkgdir" dist/*.whl
    install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"

    local _command=psclip
    # The stable v1.0.0 source archive still ships the original launcher.
    [[ -x "$pkgdir/usr/bin/$_command" ]] || _command=clipforge
    install -Dm644 "docs/$_command.1" "$pkgdir/usr/share/man/man1/$_command.1"

    local _site
    _site="$(python -c 'import site; print(site.getsitepackages()[0])')"
    install -d \
        "$pkgdir/usr/share/bash-completion/completions" \
        "$pkgdir/usr/share/zsh/site-functions"
    PYTHONPATH="$pkgdir$_site" _TYPER_COMPLETE_TEST_DISABLE_SHELL_DETECTION=1 \
        "$pkgdir/usr/bin/$_command" --show-completion bash \
        > "$pkgdir/usr/share/bash-completion/completions/$_command"
    PYTHONPATH="$pkgdir$_site" _TYPER_COMPLETE_TEST_DISABLE_SHELL_DETECTION=1 \
        "$pkgdir/usr/bin/$_command" --show-completion zsh \
        > "$pkgdir/usr/share/zsh/site-functions/_$_command"
    chmod 644 \
        "$pkgdir/usr/share/bash-completion/completions/$_command" \
        "$pkgdir/usr/share/zsh/site-functions/_$_command"
}
