"""Build-time checks for frozen code paths and bundled developer data."""

import marshal
from pathlib import Path, PurePosixPath, PureWindowsPath
import sys
import types
import zipfile

from PyInstaller.archive.readers import CArchiveReader


def main():
    bundle = Path(sys.argv[1])
    forbidden = [str(Path.home()), *sys.argv[2:]]
    patterns = [text.lower().encode(encoding) for text in forbidden for encoding in ('utf-8', 'utf-16-le')]
    count = 0

    def code_check(code):
        nonlocal count
        if not isinstance(code, types.CodeType):
            return
        count += 1
        if PureWindowsPath(code.co_filename).is_absolute() or PurePosixPath(code.co_filename).is_absolute():
            raise ValueError(f'Absolute build path in code object: {code.co_filename}')
        blob = marshal.dumps(code).lower()
        if any(pattern in blob for pattern in patterns):
            raise ValueError('Local developer path found in frozen code')
        for constant in code.co_consts:
            if isinstance(constant, types.CodeType):
                code_check(constant)

    archive = CArchiveReader(str(bundle/'Glymorph.exe'))
    for name, record in archive.toc.items():
        if record[-1] in ('s', 'm', 'M'):
            code_check(marshal.loads(archive.extract(name)))
        elif record[-1] == 'z':
            pyz = archive.open_embedded_archive(name)
            for module in pyz.toc:
                code_check(pyz.extract(module))
    for path in bundle.rglob('*'):
        if path.is_file():
            data = path.read_bytes().lower()
            if any(pattern in data for pattern in patterns):
                raise ValueError(f'Local developer path found in bundled file: {path.name}')
            if path.name == 'base_library.zip':
                with zipfile.ZipFile(path) as library:
                    for entry in library.namelist():
                        if entry.endswith('.pyc'):
                            code_check(marshal.loads(library.read(entry)[16:]))
    print(f'Bundle path audit passed: {count} code objects; no developer paths.')


if __name__ == '__main__':
    main()
