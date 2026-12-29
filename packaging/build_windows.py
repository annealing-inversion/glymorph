"""Native Windows x64 build, tests, extraction smoke test, and ZIP verification."""

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import venv
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = (3, 14, 4)


def run(command, **kwargs):
    print('Running:', ' '.join(str(p) for p in command), flush=True)
    subprocess.run([str(p) for p in command], check=True, **kwargs)


def version():
    tree = ast.parse((ROOT/'glymorph/__init__.py').read_text(encoding='utf-8'))
    return next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == '__version__' for t in node.targets))


def smoke(executable, destination):
    environment = os.environ.copy()
    for key in ('PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV'):
        environment.pop(key, None)
    # A frozen application must work with no Python executable on PATH.
    windows = Path(os.environ['SystemRoot'])  # Windows environment lookup is case-insensitive.
    environment['PATH'] = str(windows/'System32')+';'+str(windows)
    run([executable, '--smoke-test', destination], env=environment, cwd=destination.parent, timeout=120)
    report = json.loads((destination/'smoke-result.json').read_text(encoding='utf-8'))
    if not all(report[key] for key in ('passed', 'frozen', 'source_unchanged',
                                       'live_preview_matches', 'cancellation_cleaned')):
        raise RuntimeError(f'Frozen GUI smoke test failed: {report}')
    return report


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work-dir', type=Path, default=ROOT/'build/windows')
    parser.add_argument('--dist-dir', type=Path, default=ROOT/'dist')
    args = parser.parse_args()
    if sys.platform != 'win32' or platform.machine().upper() != 'AMD64' or sys.version_info[:3] != PYTHON_VERSION:
        parser.error('Build with native Windows x64 CPython 3.14.4, not WSL Python or an ARM interpreter.')
    work, dist = args.work_dir.resolve(), args.dist_dir.resolve()
    marker = work/'.glymorph-build-root'
    if work.exists() and any(work.iterdir()) and not marker.is_file():
        parser.error('Work directory must be empty or a previously marked Glymorph build directory.')
    work.mkdir(parents=True, exist_ok=True)
    marker.touch()
    dist.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    environment.pop('PYTHONPATH', None)
    environment.pop('PYTHONHOME', None)
    virtual = work/'venv'
    if not (virtual/'Scripts/python.exe').exists():
        venv.EnvBuilder(with_pip=True).create(virtual)
    python = virtual/'Scripts/python.exe'
    run([python, '-m', 'pip', 'install', '--disable-pip-version-check', '--only-binary=:all:',
         '--require-hashes', '-r', ROOT/'packaging/requirements-windows.lock'], env=environment)
    run([python, '-m', 'unittest', 'discover', '-s', 'tests', '-v'], cwd=ROOT, env=environment)
    # Fail rather than silently skipping Tk due to a missing desktop/runtime.
    run([python, '-c', 'import tkinter; r=tkinter.Tk(); r.update(); r.destroy()'], env=environment)
    stage, frozen, extracted = work/'stage', work/'frozen', work/'解压 验证'
    for directory in (stage, frozen, extracted):
        if directory.exists():
            shutil.rmtree(directory)
    (stage/'glymorph').mkdir(parents=True)
    source_hash = hashlib.sha256()
    for path in sorted((ROOT/'glymorph').glob('*.py')):
        shutil.copyfile(path, stage/'glymorph'/path.name)
        source_hash.update(path.name.encode()+b'\0'+path.read_bytes())
    for name in ('windows_entry.py', 'Glymorph.spec'):
        shutil.copyfile(ROOT/'packaging'/name, stage/name)
    run([python, '-m', 'PyInstaller', '--noconfirm', '--clean', '--distpath', frozen,
         '--workpath', work/'pyinstaller', stage/'Glymorph.spec'], cwd=stage, env=environment)
    bundle = frozen/'Glymorph'
    package_name = f'Glymorph-{version()}-windows-x64'
    (bundle/'使用说明.txt').write_text(
        f'Glymorph {version()} Windows x64 便携版\n\n'
        '请完整解压所有文件，再双击 Glymorph.exe。无需安装 Python。\n'
        '不要单独移动 Glymorph.exe；它需要旁边的 _internal 文件夹。\n\n'
        '1. 选择自己的 .gfont 字体，等待读取名称和字符数量。\n'
        '2. 选择输出位置。每次生成都会建立新的结果目录。\n'
        '3. 至少勾选一种变形。标准长短 0.85～1.15，局部缩放 0.75～1.25。\n'
        '4. 设置套数，可填名称前缀。右侧输入句子预览，点击“换一组”可更换随机种子。\n'
        '5. 在高级设置中可选截断正态分布或曲率延续。点击“生成字体”，等待校验完成。\n'
        '6. 打开输出文件夹，或在浏览器查看对比预览。重复的轨迹会在界面中提示。\n\n'
        '成功生成后会在本机记住参数。点击“恢复默认设置”即可重置。\n'
        '出现错误时，可点击“复制日志与错误详情”。字体在本地处理，不会上传。\n'
        'Windows 10/11 x64；此构建未做代码签名。\n', encoding='utf-8-sig')
    licenses = bundle/'第三方许可'
    licenses.mkdir()
    python_license = Path(sys.base_prefix)/'LICENSE.txt'
    if not python_license.is_file():
        raise RuntimeError('Cannot locate Python license for redistribution')
    shutil.copyfile(python_license, licenses/'Python.txt')
    # Tk license terms are shipped with the official Python installation.
    for directory in (Path(sys.base_prefix)/'tcl').glob('*'):
        if (directory/'license.terms').is_file():
            shutil.copyfile(directory/'license.terms', licenses/(directory.name+'.txt'))
    # Include notices for the bootloader and its build-time dependencies.
    site_packages = virtual/'Lib/site-packages'
    for metadata in sorted(site_packages.glob('*.dist-info')):
        for notice in metadata.rglob('*'):
            if notice.is_file() and notice.name.lower().startswith(('license', 'copying', 'notice')):
                target = licenses/metadata.name/notice.relative_to(metadata)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(notice, target)
    dependency_info = subprocess.check_output([python, '-m', 'pip', 'list', '--format=json'], env=environment, text=True)
    build_info = {'version': version(), 'architecture': 'x64', 'python': platform.python_version(),
                  'source_sha256': source_hash.hexdigest(), 'dependencies': json.loads(dependency_info),
                  'lock_sha256': hashlib.sha256((ROOT/'packaging/requirements-windows.lock').read_bytes()).hexdigest()}
    (bundle/'build-info.json').write_text(json.dumps(build_info, indent=2)+'\n', encoding='utf-8')
    run([python, ROOT/'packaging/audit_windows_bundle.py', bundle, work, ROOT], env=environment)
    entries = {}
    for path in sorted(bundle.rglob('*')):
        if path.is_file():
            relative = path.relative_to(bundle)
            if path.suffix.lower() in ('.gfont', '.py', '.ps1') or any(p in ('.git', 'tests', 'analysis', 'output', '.aws') for p in relative.parts):
                raise RuntimeError(f'Unexpected file in bundle: {relative}')
            entries[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    (bundle/'files.sha256.json').write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding='utf-8')
    # Keep candidate output in the build directory until its extracted EXE passes.
    archive = work/(package_name+'.zip')
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(bundle.rglob('*')):
            if path.is_file():
                info = zipfile.ZipInfo(package_name+'/'+path.relative_to(bundle).as_posix(), (2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, path.read_bytes())
    with zipfile.ZipFile(archive) as z:
        if z.testzip() is not None:
            raise RuntimeError('ZIP CRC verification failed')
        z.extractall(extracted)
    app_dir = extracted/package_name
    for relative, digest in entries.items():
        if hashlib.sha256((app_dir/relative).read_bytes()).hexdigest() != digest:
            raise RuntimeError(f'Extracted file mismatch: {relative}')
    # Run the EXTRACTED artifact, including actual Tk window and generation.
    report = smoke(app_dir/'Glymorph.exe', extracted/'中文 冒烟结果')
    # Keep host-specific paths out of the shareable build verification report.
    report['output'] = '中文 冒烟结果/中文 输出位置/(new result directory)'
    report['archive_sha256'] = hashlib.sha256(archive.read_bytes()).hexdigest()
    verified_archive = dist/archive.name
    temporary_archive = dist/(archive.name+'.tmp')
    shutil.copyfile(archive, temporary_archive)
    temporary_archive.replace(verified_archive)
    (dist/(package_name+'-verification.json')).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    (dist/(package_name+'.sha256')).write_text(report['archive_sha256']+'  '+archive.name+'\n')
    print(f'Verified portable archive: {verified_archive}', flush=True)


if __name__ == '__main__':
    main()
