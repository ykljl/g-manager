"""生成管理员初始登录资料，并把密码摘要写入部署配置。"""

import argparse  # Python 标准库。指定部署配置文件和初始凭据保存位置。
from getpass import getpass  # Python 标准库。手动设置密码时关闭终端回显。
from pathlib import Path  # Python 标准库。安全处理本机配置文件路径。
from secrets import token_urlsafe  # Python 标准库。生成足够随机的初始密码。
import sys  # Python 标准库。复用项目后台的密码摘要逻辑。

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from server.passwords import hash_password, valid_username  # 项目模块。与登录校验使用同一算法。


def main():
    """生成或重设账号密码。配置中仅写摘要，保留其他原有部署参数。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--credentials", type=Path)
    parser.add_argument("--username", default="admin")
    parser.add_argument("--initialize", action="store_true")
    args = parser.parse_args()
    data = args.env_file.read_text(encoding="utf-8-sig").splitlines()
    if args.initialize and any(line.startswith("GM_ADMIN_PASSWORD_HASH=") and line.split("=", 1)[1] for line in data):
        return
    if not valid_username(args.username):
        raise SystemExit("管理员账号格式无效")
    if args.credentials:
        password = token_urlsafe(24)
    else:
        password = getpass("管理员密码: ")
        if password != getpass("再次输入: "):
            raise SystemExit("两次输入不同")
    digest = hash_password(password)
    if args.credentials:
        args.credentials.write_text(f"账号: {args.username}\n密码: {password}\n", encoding="utf-8-sig")
    changed = [line for line in data if not line.startswith(("GM_ADMIN_TOKEN=", "GM_ADMIN_USERNAME=", "GM_ADMIN_PASSWORD_HASH="))]
    changed.extend(("GM_ADMIN_USERNAME=" + args.username, "GM_ADMIN_PASSWORD_HASH=" + digest))
    args.env_file.write_text("\n".join(changed) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
