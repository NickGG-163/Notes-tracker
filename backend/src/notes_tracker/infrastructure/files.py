"""Извлечение текста из поддерживаемых готовых файлов."""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, BadZipFile

from docx import Document
from pypdf import PdfReader

from notes_tracker.domain.entities import UserError


def extract_text(filename: str, data: bytes, max_chars: int = 200_000) -> str:
    suffix = Path(filename).suffix.lower()
    try:
        if suffix in {".txt", ".md", ".markdown"}:
            text = data.decode("utf-8-sig")
        elif suffix == ".pdf":
            reader = PdfReader(BytesIO(data))
            if reader.is_encrypted:
                raise UserError("PDF защищён паролем. Пришли доступный текст документа.")
            if len(reader.pages) > 100:
                raise UserError("В первой версии поддерживаются PDF до 100 страниц.")
            text = "\n\n".join(page.extract_text() or "" for page in reader.pages)
        elif suffix == ".docx":
            with ZipFile(BytesIO(data)) as archive:
                if sum(info.file_size for info in archive.infolist()) > 50 * 1024 * 1024:
                    raise UserError("Распакованный документ слишком большой.")
            document = Document(BytesIO(data))
            parts = [paragraph.text for paragraph in document.paragraphs]
            parts.extend(" | ".join(cell.text for cell in row.cells) for table in document.tables for row in table.rows)
            text = "\n".join(parts)
        else:
            raise UserError("Поддерживаются TXT и Markdown в UTF-8, DOCX и текстовые PDF.")
    except UserError:
        raise
    except (UnicodeError, BadZipFile, ValueError, KeyError):
        raise UserError("Не удалось прочитать файл. Проверь формат; текстовые файлы должны быть в UTF-8.") from None
    except Exception:
        raise UserError("Не удалось извлечь текст из документа. Попробуй отправить его в TXT.") from None
    text = text.replace("\x00", "").strip()
    if not text:
        raise UserError("В файле не найден текст. Распознавание сканов пока не подключено.")
    if len(text) > max_chars:
        raise UserError(f"Файл содержит больше {max_chars:,} символов. Раздели его на несколько файлов.")
    return text


def document_chunks(text: str, size: int):
    if size < 500:
        raise ValueError("Размер фрагмента слишком мал")
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = text.rfind("\n", start + size // 2, end)
            if boundary > start:
                end = boundary
        yield text[start:end]
        if end == len(text):
            break
        start = end - min(300, (end - start) // 4)
