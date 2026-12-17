# Maintainer: Aakash <https://github.com/Aak4shz/Personal_ClipForge>

pkgname=personal-clipforge
pkgver=2.1.0
pkgrel=1
pkgdesc="Offline terminal workspace for splitting videos into verified WebM clips under a hard 4 MiB cap"
arch=('any')
url="https://github.com/Aak4shz/Personal_ClipForge"
license=('GPL-3.0-only')
conflicts=('clipforge')
depends=(
    'ffmpeg'
    'python>=3.11'
    'python-psutil>=7.2.2'
    'python-pydantic>=2.14.2'
    'python-pillow>=13.0.0'
    'python-rich>=15.0.0'
    'python-typer>=0.29.1'
    'python-yaml>=6.0.3'
    'python-textual>=8'
    'python-textual<9'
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
# scripts/build-arch-package.sh supplies the archive and checksum for the release commit.
source=()
sha256sums=()

build() {
    cd "Personal_ClipForge-$pkgver"
    /usr/bin/python -m build --wheel --no-isolation
}

check() {
    cd "Personal_ClipForge-$pkgver"
    local _wheel=(dist/*.whl)
    PYTHONPATH="$PWD/${_wheel[0]}" /usr/bin/python -c 'from clipforge.tui.launcher import run; run()' --version
}

package() {
    cd "Personal_ClipForge-$pkgver"
    /usr/bin/python -m installer --destdir="$pkgdir" dist/*.whl
    install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"

    install -Dm644 docs/psclip.1 "$pkgdir/usr/share/man/man1/psclip.1"
}
