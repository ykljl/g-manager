"""在受保护的目录保存、校验和清理 PNG 证据。"""

from base64 import b64decode  # Python 标准库：解码在 JSON 中传输的图片。
from binascii import Error as Base64Error  # Python 标准库：识别损坏的 Base64。
from hashlib import sha256  # Python 标准库：计算图片完整性摘要。
from io import BytesIO  # Python 标准库：在内存中验证并重新编码图片。
from os import O_CREAT, O_EXCL, O_WRONLY, fdopen, fsync, open as open_file  # Python 标准库：独占方式创建证据。
from pathlib import Path  # Python 标准库：保护本地证据路径边界。
from uuid import uuid4  # Python 标准库：生成不可预测的证据标识。

from fastapi import HTTPException  # FastAPI：向客户端返回明确的图片校验错误。
from PIL import Image, UnidentifiedImageError  # Pillow：检查 PNG 内容并重编码，去掉元数据。
from sqlalchemy.orm import Session  # SQLAlchemy：将证据记录写入当前数据库事务。

from .models import EvidenceFile  # 项目模块：证据表只保存随机标识和摘要。
from .schemas import MAX_PNG_BYTES  # 项目模块：共用证据文件大小限制。


class EvidenceStore:
    """证据存储只能通过随机 ID 访问，磁盘目录不能作为静态资源暴露。"""

    def __init__(self, root: Path):
        """创建证据根目录。部署时在 Windows 通过项目目录 ACL 限制访问。"""
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)

    def path(self, evidence_id: str) -> Path:
        """把十六进制证据标识映射到根目录文件。"""
        return self.root / f"{evidence_id}.png"

    def save(
        self, session: Session, run_id: int, kind: str, encoded: str | None, pending_files: list[Path]
    ) -> str | None:
        """校验 PNG 后记录证据。外层事务失败时用 pending_files 清理已写文件。"""
        if not encoded:
            return None
        try:
            raw = b64decode(encoded, validate=True)
            if not raw or len(raw) > MAX_PNG_BYTES:
                raise ValueError("证据图片超出大小限制")
            with Image.open(BytesIO(raw), formats=["PNG"]) as original:
                if original.width > 2400 or original.height > 2400 or original.n_frames != 1:
                    raise ValueError("证据图片尺寸超出限制")
                # 复制像素到没有附加信息的新图像，去掉原始 PNG 的文本和配置元数据。
                source = original.convert("RGB")
                normalized = Image.new("RGB", source.size)
                normalized.paste(source)
                output = BytesIO()
                normalized.save(output, format="PNG")
            png = output.getvalue()
            if len(png) > MAX_PNG_BYTES:
                raise ValueError("规范化后的证据图片超出大小限制")
        except (Base64Error, ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError) as error:
            raise HTTPException(422, "证据截图必须是 3 MiB 以内的单帧 PNG 图片") from error

        identifier = uuid4().hex
        target = self.path(identifier)
        # O_EXCL 防止重名或意外覆盖。先写完文件，再由外层事务提交数据库引用。
        descriptor = open_file(target, O_WRONLY | O_CREAT | O_EXCL, 0o600)
        pending_files.append(target)
        with fdopen(descriptor, "wb") as stream:
            stream.write(png)
            stream.flush()
            fsync(stream.fileno())
        session.add(EvidenceFile(id=identifier, run_id=run_id, kind=kind, sha256=sha256(png).hexdigest(), size_bytes=len(png)))
        session.flush()
        return identifier
