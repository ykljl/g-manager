"""生成不可覆盖的本地发行目录；程序与旧版保持相同的目录深度。"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / 'dist'
VERSION = re.compile(r'v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')


def next_version(current, bump):
    major, minor, patch = current
    return {'patch': (major, minor, patch + 1), 'minor': (major, minor + 1, 0),
            'major': (major + 1, 0, 0)}[bump]


def snapshot(target):
    names = subprocess.check_output(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'], cwd=ROOT)
    with ZipFile(target, 'x', ZIP_DEFLATED) as archive:
        for raw in sorted(set(names.split(b'\0')) - {b''}):
            path = Path(raw.decode('utf-8'))
            source = ROOT / path
            if not source.exists():
                continue
            if path.parts[0] not in {'backend', 'frontend', 'collector', 'docs', 'scripts'} and str(path) not in {
                'Dockerfile', 'Caddyfile', 'compose.yaml', 'compose.existing-proxy.yaml', '.dockerignore',
                '.gitignore', '.gitattributes', '.env.example', 'README.md', 'CHANGELOG.md', 'LICENSE'}:
                continue
            if (source.resolve() != source or not source.is_file() or
                    any(s.lower() in {'.local', '.git', 'dist', 'node_modules', '__pycache__'} for s in path.parts) or
                    (path.name.startswith('.env') and str(path) != '.env.example') or
                    path.suffix.lower() in {'.env', '.pem', '.key', '.pfx', '.db', '.sqlite', '.sqlite3', '.log', '.exe', '.zip'} or
                    path.name.lower() in {'collector.json', 'credentials.json'}):
                raise ValueError(f'Check source archive input: {path}')
            archive.write(source, path.as_posix())


def release(args):
    if DIST.is_symlink() or DIST.is_junction():
        raise ValueError('Unexpected dist link')
    DIST.mkdir(exist_ok=True)
    versions = [tuple(map(int, m.groups())) for p in DIST.iterdir() if (m := VERSION.fullmatch(p.name))]
    latest = max(versions, default=(0, 0, 0))
    if args.version:
        match = VERSION.fullmatch(args.version)
        if not match:
            raise ValueError('Expected vMAJOR.MINOR.PATCH')
        version = tuple(map(int, match.groups()))
    else:
        version = next_version(latest, args.bump) if versions else (0, 1, 0)
    if version <= latest:
        raise ValueError('Version must be newer than existing releases; refusing overwrite')
    tag = 'v' + '.'.join(map(str, version))
    destination = DIST / tag
    if args.baseline and versions:
        raise ValueError('Only the first release can import the legacy bundle')
    with TemporaryDirectory(dir=ROOT / '.local', prefix='gm-release-') as scratch:
        base = Path(scratch)
        staging = base / tag
        staging.mkdir()
        source_zip = staging / f'g-manager-{tag}-source.zip'
        snapshot(source_zip)
        if args.baseline:
            bundle = DIST / 'G Manager'
            if bundle.resolve() != bundle or any(p.is_symlink() or p.is_junction() for p in bundle.rglob('*')):
                raise ValueError('Unexpected link in legacy bundle')
        else:
            # 从快照构建，避免打包期间的源码改动混入该版。
            with ZipFile(source_zip) as archive:
                archive.extractall(base / 'src')
            subprocess.run([sys.executable, '-m', 'PyInstaller', '--distpath', str(base / 'output'),
                            '--workpath', str(base / 'work'), 'collector/windows-app.spec'], cwd=base / 'src', check=True)
            bundle = base / 'output' / 'G Manager'
        server_dir = staging / '服务器版'
        local_dir = staging / 'Windows本地版'
        server_dir.mkdir()
        local_dir.mkdir()

        server_url = os.environ.get('GM_CLOUD_URL', '').strip().rstrip('/') or 'https://your-server.example'
        # 服务器版仅需桌面客户端：所有账号检测、保活和浏览器均由云端服务器托管运行。
        shutil.copy2(bundle / 'G Manager.exe', server_dir / 'G Manager.exe')
        shutil.copytree(bundle / '_internal', server_dir / '_internal')
        (server_dir / 'edition.txt').write_text('server\n', encoding='utf-8')
        (server_dir / '使用说明.txt').write_text(
            f'G Manager {tag} · 服务器版\n'
            f'1. 直接双击 G Manager.exe 打开云端工作台，或在浏览器访问：{server_url}\n'
            '2. 所有环境配置、代理测试、地区核验与静默保活均由云端服务器 24 小时执行，本机无需常驻采集端。\n'
            f'3. 服务器端部署源码包位于上一级目录的 g-manager-{tag}-source.zip。\n',
            encoding='utf-8-sig',
        )

        # Windows 本地版为纯桌面客户端：双击 G Manager.exe 自动拉起与回收本机服务。
        for filename in ('G Manager.exe', 'g-manager-worker.exe'):
            shutil.copy2(bundle / filename, local_dir / filename)
        shutil.copytree(bundle / '_internal', local_dir / '_internal')
        (local_dir / 'edition.txt').write_text('local\n', encoding='utf-8')
        (local_dir / '使用说明.txt').write_text(
            f'G Manager {tag} · Windows 本地版（纯桌面软件）\n'
            '1. 直接双击本目录 G Manager.exe 即可打开使用，无需启动额外脚本，也不用开网页或联网域名。\n'
            '2. 打开软件时会自动在后台启动本机服务与采集器，关闭软件窗口时自动结束清理。\n'
            '3. 本机隔离浏览器配置、SQLite 台账与日志均保存在项目 .local 目录。\n',
            encoding='utf-8-sig',
        )

        server_zip = staging / f'g-manager-{tag}-server-x64.zip'
        local_zip = staging / f'g-manager-{tag}-windows-local-x64.zip'
        for archive_path, edition_dir in ((server_zip, server_dir), (local_zip, local_dir)):
            with ZipFile(archive_path, 'x', ZIP_DEFLATED, compresslevel=3) as archive:
                for item in sorted(edition_dir.rglob('*')):
                    if item.is_file():
                        archive.write(item, f'{tag}/{edition_dir.name}/{item.relative_to(edition_dir).as_posix()}')

        notes = staging / '更新说明.txt'
        notes.write_text(
            f'G Manager {tag}\n{datetime.now().astimezone().isoformat(timespec="seconds")}\n{args.notes}\n'
            '安装包与版本说明：\n'
            f'  - G-Manager-{tag[1:]}-win-x64-Setup.exe：标准 Windows 64位 (x64) 安装向导，可选安装目录与本地版/服务器版，自动添加桌面快捷方式。\n'
            f'  - 服务器版：连接 {server_url}，无需本机常驻后台服务（支持软件或网页访问）。\n'
            '  - Windows本地版：纯 Windows 桌面软件，直接双击 G Manager.exe 即自动启停本机后台，无需网页或域名。\n',
            encoding='utf-8-sig',
        )
        hash_targets = [
            server_zip, local_zip, source_zip, notes,
            server_dir / 'G Manager.exe',
            local_dir / 'G Manager.exe',
            local_dir / 'g-manager-worker.exe',
        ]
        setup_script = ROOT / 'scripts' / 'g-manager-setup.iss'
        iscc_candidates = [
            shutil.which('ISCC.exe'),
            shutil.which('iscc'),
            os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Programs', 'Inno Setup 6', 'ISCC.exe'),
            r'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
            r'C:\Program Files\Inno Setup 6\ISCC.exe',
        ]
        iscc = next((p for p in iscc_candidates if p and Path(p).is_file()), None)
        if not args.baseline and iscc and setup_script.is_file():
            ver_num = tag[1:]
            icon_file = base / 'g-manager.ico'
            png_source = ROOT / 'frontend' / 'public' / 'g-manager.png'
            iscc_args = [
                iscc,
                '/Q',
                f'/DAppVersion={ver_num}',
                f'/DStageDir={staging}',
                f'/DOutputDir={staging}',
                f'/DRepoRoot={ROOT}',
            ]
            if png_source.is_file():
                from PIL import Image
                with Image.open(png_source) as img:
                    img.save(icon_file, format='ICO', sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
                iscc_args.append(f'/DIconFile={icon_file}')
            iscc_args.append(str(setup_script))
            subprocess.run(iscc_args, check=True)
            setup_exe = staging / f'G-Manager-{ver_num}-win-x64-Setup.exe'
            if setup_exe.is_file():
                hash_targets.insert(0, setup_exe)
        with (staging / 'SHA256SUMS.txt').open('x', encoding='utf-8') as sums:
            for item in hash_targets:
                with item.open('rb') as stream:
                    rel = item.relative_to(staging).as_posix()
                    sums.write(f'{hashlib.file_digest(stream, "sha256").hexdigest()}  {rel}\n')
        # Windows 下 rename 不覆盖已有目录；并发构建至多一个版本发布成功。
        if os.path.lexists(destination) or destination.parent.resolve() != DIST:
            raise FileExistsError(destination)
        staging.rename(destination)
    print(tag)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--version')
    parser.add_argument('--bump', choices=['patch', 'minor', 'major'], default='patch')
    parser.add_argument('--notes', default='常规维护更新')
    parser.add_argument('--baseline', action='store_true')
    release(parser.parse_args())
