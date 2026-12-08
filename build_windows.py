"""Build the single-file Windows desktop release without unused Qt modules."""
import argparse
from pathlib import Path
from shutil import copyfile, copyfileobj, copytree
from tempfile import TemporaryDirectory

from PyInstaller.__main__ import run
from PyInstaller.archive.readers import CArchiveReader

EXCLUDED = (
    'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'PySide6.QtWebEngineQuick',
    'PySide6.QtWebChannel', 'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtQuickWidgets',
    'PySide6.QtMultimedia', 'PySide6.QtMultimediaWidgets', 'PySide6.QtPdf', 'PySide6.QtPdfWidgets',
    'PySide6.QtOpenGL', 'PySide6.QtOpenGLWidgets', 'numpy', 'PIL',
)


def build(output, *, onedir=False):
    root = Path(__file__).resolve().parent
    icon = root / 'renamer.ico'
    output = output.resolve()
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory(prefix='renamer-build-') as tmp:
        stage = Path(tmp)
        copyfile(icon, stage / icon.name)
        run([
            '--onedir' if onedir else '--onefile', '--noconsole', '--noupx', '--log-level', 'WARN',
            '--name', output.name if onedir else output.stem, '--specpath', tmp,
            '--workpath', str(stage / 'work'), '--distpath', str(stage / 'dist'),
            '--paths', str(root), '--icon', str(icon), '--add-data=renamer.ico:.',
            '--hidden-import', 'PySide6.QtSvg',
            '--collect-submodules', 'babelfish.converters',
            '--collect-submodules', 'guessit', '--collect-submodules', 'rebulk',
            '--copy-metadata', 'babelfish',
            *[arg for pkg in ('guessit', 'rebulk', 'babelfish', 'pymediainfo')
              for arg in ('--collect-data', pkg)],
            *[arg for mod in EXCLUDED for arg in ('--exclude-module', mod)],
            str(root / 'renamer_clone.py'),
        ])
        source = stage / 'dist' / output.name
        if onedir:
            bundled = source / '_internal'
            assert (source / (output.name + '.exe')).is_file(), 'Launcher missing'
            assert any(bundled.rglob('mediainfo.dll')), 'MediaInfo DLL missing'
            assert (bundled / icon.name).read_bytes() == icon.read_bytes(), 'Window icon missing'
            copytree(source, output)
            print(f'{output}: portable directory')
            return
        archive = CArchiveReader(str(source))
        names = [n.replace(chr(92), '/').lower() for n in archive.toc]
        assert not any('webengine' in n or n.startswith(('numpy/', 'numpy.libs/', 'pil/')) for n in names)
        assert any(n.endswith('/mediainfo.dll') for n in names), 'MediaInfo DLL missing'
        assert archive.extract(icon.name) == icon.read_bytes(), 'Window icon missing'
        with source.open('rb') as src, output.open('xb') as dst:
            copyfileobj(src, dst)
    print(f'{output}: {output.stat().st_size:,} bytes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='Path to a new .exe file')
    parser.add_argument('--onedir', action='store_true', help='Build a portable folder without unpacking at startup')
    args = parser.parse_args()
    if not args.onedir and args.output.suffix.lower() != '.exe':
        parser.error('output must end in .exe')
    build(args.output, onedir=args.onedir)
