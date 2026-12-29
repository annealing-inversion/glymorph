# Builds only from the allowlisted staging tree created by build_windows.py.
from pathlib import Path

stage = Path(SPECPATH)
a = Analysis([str(stage / 'windows_entry.py')], pathex=[str(stage)],
             binaries=[], datas=[], hiddenimports=[],
             hookspath=[], hooksconfig={}, runtime_hooks=[],
             excludes=['unittest', 'test', 'pytest'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='Glymorph',
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=False, disable_windowed_traceback=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='Glymorph')
