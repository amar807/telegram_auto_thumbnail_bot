import os
import re
import io
import sqlite3
import hashlib
import logging
import unicodedata
import asyncio
from html import escape
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.ext import Application, MessageHandler, ContextTypes, filters

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO
)
log = logging.getLogger("auto-thumbnail")

BOT_TOKEN = os.environ["BOT_TOKEN"]
SOURCE_CHANNEL_ID = int(os.environ["SOURCE_CHANNEL_ID"])
DESTINATION_CHANNEL_ID = int(os.environ["DESTINATION_CHANNEL_ID"])

DIRECT_SEARCH_URL = os.environ["DIRECT_SEARCH_URL"]
GROUP_URL = os.environ["GROUP_URL"]
MAIN_CHANNEL_URL = os.environ["MAIN_CHANNEL_URL"]

DB_PATH = os.getenv("DB_PATH", "seen_posts.db")

QUALITY_WORDS = (
    "480p", "720p", "1080p", "2160p", "4k", "8k",
    "web-dl", "web dl", "webrip", "web rip", "bluray",
    "blu-ray", "brrip", "bdrip", "hdrip", "hdtv",
    "dvdrip", "nf", "amzn", "dsnp", "hmax", "atvp",
    "x264", "x265", "h264", "h265", "hevc", "av1",
    "aac", "ddp", "dd+", "dd5", "dts", "esubs",
    "dual audio", "hindi", "english", "french", "org",
    "proper", "repack", "mkv", "mp4"
)

YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
FILENAME_LABEL_RE = re.compile(r"^\s*(?:filename|file\s*name)\s*:\s*", re.I)


def db_connect():
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS posted (
            caption_hash TEXT PRIMARY KEY,
            source_message_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    con.commit()
    return con


def normalized_caption(caption: str) -> str:
    value = unicodedata.normalize("NFKC", caption or "")
    value = value.replace("\u200b", "").replace("\ufeff", "")
    return " ".join(value.casefold().split())


def caption_hash(caption: str, message_id: int) -> str:
    normalized = normalized_caption(caption)
    # If a post has no caption, deduplicate by Telegram message ID instead.
    key = normalized if normalized else f"empty-caption-message-{message_id}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def clean_title(caption: str) -> str:
    text = unicodedata.normalize("NFKC", caption or "").strip()
    text = FILENAME_LABEL_RE.sub("", text)
    text = text.splitlines()[0].strip() if text else ""

    # Remove common file extensions and filename separators.
    text = re.sub(r"\.(mkv|mp4|avi|mov|wmv)$", "", text, flags=re.I)
    text = text.replace("_", " ")
    text = re.sub(r"\s+", " ", text).strip(" .-_")

    # A year usually marks the end of the movie title
    year_match = YEAR_RE.search(text)
    if year_match:
        before_year = text[:year_match.start()].strip(" .-_")
        if before_year:
            text = before_year
        else:
            text = text[year_match.end():].strip(" .-_")
    else:
        lowered = text.casefold()
        cut_positions = []
        for word in QUALITY_WORDS:
            pattern = r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])"
            match = re.search(pattern, lowered)
            if match:
                cut_positions.append(match.start())
        if cut_positions:
            text = text[:min(cut_positions)].strip(" .-_")

    # Tidy residual punctuation while preserving the title's words.
    text = re.sub(r"[\[\](){}]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" .-_")
    return text or "New Video"


def extract_quality(caption: str) -> str:
    text = unicodedata.normalize("NFKC", caption or "").replace("_", " ")
    found = []
    patterns = [
        r"\b480p\b", r"\b720p\b", r"\b1080p\b", r"\b2160p\b", r"\b4K\b",
        r"\bWEB[\s-]?DL\b", r"\bWEBRip\b", r"\bBluRay\b", r"\bHDRip\b",
        r"\bHEVC\b", r"\bx265\b", r"\bx264\b", r"\bDual Audio\b",
        r"\bHindi\b", r"\bEnglish\b"
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.I)
        if match:
            value = match.group(0).upper() if match.group(0).lower() in {
                "webrip", "hevc", "x265", "x264", "hdrip", "bluray"
            } else match.group(0)
            if value.casefold() not in [x.casefold() for x in found]:
                found.append(value)
    return " • ".join(found[:4])


def load_font(size: int, bold: bool = True):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def wrap_title(draw, title, font, max_width, max_lines=2):
    words = title.split()
    lines = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textbbox((0, 0), trial, font=font)[2] <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)

    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and draw.textbbox((0, 0), last + "…", font=font)[2] > max_width:
            last = last[:-1].rstrip()
        lines[-1] = (last + "…") if last else "…"
    return lines


def make_thumbnail(raw_bytes: bytes, title: str, quality: str) -> io.BytesIO:
    image = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    image.thumbnail((1280, 720), Image.Resampling.LANCZOS)

    width, height = image.size
    band_height = max(85, int(height * 0.34))
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_overlay = ImageDraw.Draw(overlay)

    # Semi-transparent dark strip at the bottom for readable text.
    for y in range(height - band_height, height):
        alpha = int(205 * ((y - (height - band_height)) / max(1, band_height)) ** 0.55)
        draw_overlay.line((0, y, width, y), fill=(0, 0, 0, alpha))
    image = Image.alpha_composite(image.convert("RGBA"), overlay)
    draw = ImageDraw.Draw(image)

    margin = max(14, int(width * 0.035))
    title_size = max(20, min(54, int(width * 0.065)))
    title_font = load_font(title_size)
    quality_font = load_font(max(13, int(title_size * 0.42)), bold=False)

    lines = wrap_title(draw, title, title_font, width - margin * 2, 2)
    line_height = int(title_size * 1.18)
    quality_height = int(title_size * 0.65) if quality else 0
    total_height = len(lines) * line_height + quality_height
    y = max(height - band_height + 8, height - margin - total_height)

    for line in lines:
        draw.text((margin + 2, y + 2), line, font=title_font, fill=(0, 0, 0, 220))
        draw.text((margin, y), line, font=title_font, fill=(255, 255, 255, 255))
        y += line_height

    if quality:
        draw.text((margin, min(height - margin, y + 2)), quality,
                  font=quality_font, fill=(230, 230, 230, 255))

    output = io.BytesIO()
    image.convert("RGB").save(output, format="JPEG", quality=90, optimize=True)
    output.seek(0)
    return output


def get_media_thumbnail(message):
    media = message.video or message.document
    if not media:
        return None
    mime = getattr(media, "mime_type", None)
    if message.document and (not mime or not mime.startswith("video/")):
        return None
    return getattr(media, "thumbnail", None) or getattr(media, "thumb", None)


async def handle_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.channel_post
    if not message or message.chat_id != SOURCE_CHANNEL_ID:
        return

    caption = message.caption or message.text or ""
    thumbnail = get_media_thumbnail(message)
    if not thumbnail:
        log.info("Skipped message %s: no Telegram thumbnail attached", message.message_id)
        return

    title = clean_title(caption)
    quality = extract_quality(caption)
    digest = caption_hash(caption, message.message_id)

    con = db_connect()
    try:
        exists = con.execute(
            "SELECT 1 FROM posted WHERE caption_hash = ?", (digest,)
        ).fetchone()
        if exists:
            log.info("Duplicate caption skipped: %s", title)
            return

        tg_file = await context.bot.get_file(thumbnail.file_id)
        raw_bytes = await tg_file.download_as_bytearray()
        final_image = make_thumbnail(bytes(raw_bytes), title, quality)

        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("🔎 Direct Search", url=DIRECT_SEARCH_URL),
            InlineKeyboardButton("👥 Group", url=GROUP_URL),
            InlineKeyboardButton("📢 Main Channel", url=MAIN_CHANNEL_URL)
        ]])

        post_caption = f"<b>{escape(title)}</b>"
        if quality:
            post_caption += f"\n<code>{escape(quality)}</code>"

        await context.bot.send_photo(
            chat_id=DESTINATION_CHANNEL_ID,
            photo=InputFile(final_image, filename="movie-thumbnail.jpg"),
            caption=post_caption,
            parse_mode="HTML",
            reply_markup=keyboard
        )

        con.execute(
            "INSERT INTO posted (caption_hash, source_message_id, title) VALUES (?, ?, ?)",
            (digest, message.message_id, title)
        )
        con.commit()
        log.info("Posted: %s", title)

    except Exception:
        log.exception("Could not process source message %s", message.message_id)
    finally:
        con.close()


def main():
    # Validate URLs early so a typo is caught when the service starts.
    for name, value in [
        ("DIRECT_SEARCH_URL", DIRECT_SEARCH_URL),
        ("GROUP_URL", GROUP_URL),
        ("MAIN_CHANNEL_URL", MAIN_CHANNEL_URL)
    ]:
        if not value.startswith(("https://", "http://", "tg://")):
            raise ValueError(f"{name} must be a valid Telegram or HTTPS URL")

    app = Application.builder().token(BOT_TOKEN).build()

    # Fixed: MessageHandler + UpdateType.CHANNEL_POST (ChannelPostHandler nahi hota)
    channel_filter = (
        filters.UpdateType.CHANNEL_POST
        & filters.ChatType.CHANNEL
        & (filters.VIDEO | filters.Document.ALL)
    )
    app.add_handler(MessageHandler(channel_filter, handle_channel_post))

    log.info("Bot is running. Source=%s Destination=%s",
             SOURCE_CHANNEL_ID, DESTINATION_CHANNEL_ID)

    # Fixed: Python 3.14 event loop compatibility
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    app.run_polling(allowed_updates=["channel_post"])


if __name__ == "__main__":
    main()
