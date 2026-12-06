import os
import json
import aiosqlite
from datetime import datetime, timezone
import sys
import logging
from typing import Optional, List, Dict, Any
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("VoiceDB")
DB_PATH = os.getenv("DB_PATH", "voice_tracker.db")

# Fallback path jika berjalan di luar container Docker (misal local Windows / server tanpa /app)
if DB_PATH.startswith("/app") and (not os.path.exists("/app") or sys.platform == "win32"):
    local_data_db = os.path.join(os.path.dirname(__file__), "data", "voice_tracker.db")
    local_root_db = os.path.join(os.path.dirname(__file__), "voice_tracker.db")
    if os.path.exists(local_data_db):
        DB_PATH = local_data_db
    elif os.path.exists(local_root_db):
        DB_PATH = local_root_db
    else:
        DB_PATH = local_data_db

db_dir = os.path.dirname(DB_PATH)
if db_dir:
    os.makedirs(db_dir, exist_ok=True)


async def init_db():
    """Inisialisasi tabel voice stats dan playlists secara async."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS voice_stats (
                user_id INTEGER,
                guild_id INTEGER,
                total_seconds INTEGER DEFAULT 0,
                today_seconds INTEGER DEFAULT 0,
                last_date TEXT,
                PRIMARY KEY (user_id, guild_id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                tracks TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(user_id, guild_id, name)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS voice_247 (
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS message_log_settings (
                guild_id INTEGER PRIMARY KEY,
                log_channel_id INTEGER NOT NULL,
                log_edits INTEGER DEFAULT 1,
                ignore_bots INTEGER DEFAULT 1,
                tag_on_delete INTEGER DEFAULT 1
            )
            """
        )
        # Migrasi aman untuk DB yang sudah terlanjur dibuat tanpa kolom tag_on_delete
        async with db.execute("PRAGMA table_info(message_log_settings)") as cursor:
            cols = {row[1] for row in await cursor.fetchall()}
        if "tag_on_delete" not in cols:
            await db.execute(
                "ALTER TABLE message_log_settings ADD COLUMN tag_on_delete INTEGER DEFAULT 1"
            )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS message_cache (
                message_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                author_id INTEGER NOT NULL,
                author_name TEXT NOT NULL,
                author_display_name TEXT NOT NULL,
                author_avatar TEXT,
                author_is_bot INTEGER DEFAULT 0,
                content TEXT,
                attachments_json TEXT,
                stickers_json TEXT,
                created_at REAL NOT NULL
            )
            """
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_message_cache_created ON message_cache(created_at)"
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS channel_mirrors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_guild_id INTEGER NOT NULL,
                source_channel_id INTEGER NOT NULL,
                target_guild_id INTEGER NOT NULL,
                target_channel_id INTEGER NOT NULL,
                webhook_url TEXT NOT NULL,
                ignore_bots INTEGER DEFAULT 1,
                show_source INTEGER DEFAULT 0,
                enabled INTEGER DEFAULT 1,
                created_by INTEGER,
                UNIQUE(source_channel_id, target_channel_id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS voice_log_settings (
                guild_id INTEGER PRIMARY KEY,
                log_channel_id INTEGER NOT NULL,
                log_joins INTEGER DEFAULT 1,
                ignore_bots INTEGER DEFAULT 1,
                watch_all INTEGER DEFAULT 0,
                live_panel INTEGER DEFAULT 1,
                live_message_id INTEGER
            )
            """
        )
        # Migrasi aman untuk DB yang sudah dibuat sebelum fitur live_panel
        async with db.execute("PRAGMA table_info(voice_log_settings)") as cursor:
            vl_cols = {row[1] for row in await cursor.fetchall()}
        if "live_panel" not in vl_cols:
            await db.execute("ALTER TABLE voice_log_settings ADD COLUMN live_panel INTEGER DEFAULT 1")
        if "live_message_id" not in vl_cols:
            await db.execute("ALTER TABLE voice_log_settings ADD COLUMN live_message_id INTEGER")
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS voice_log_targets (
                guild_id INTEGER NOT NULL,
                voice_channel_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, voice_channel_id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS voice_active_sessions (
                guild_id INTEGER NOT NULL,
                voice_channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                joined_at REAL NOT NULL,
                PRIMARY KEY (guild_id, voice_channel_id, user_id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS voice_session_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                voice_channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                joined_at REAL NOT NULL,
                left_at REAL NOT NULL,
                duration_seconds INTEGER NOT NULL
            )
            """
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_voice_history_guild_ch ON voice_session_history(guild_id, voice_channel_id, left_at)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_voice_history_guild_user ON voice_session_history(guild_id, user_id, left_at)"
        )
        await db.commit()
    logger.info("📦 SQLite database initialized (async).")


async def add_voice_time(user_id: int, guild_id: int, seconds: int):
    """Menambahkan durasi voice ke user (total & today) secara non-blocking."""
    if seconds <= 0:
        return

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT total_seconds, today_seconds, last_date FROM voice_stats WHERE user_id = ? AND guild_id = ?",
            (user_id, guild_id),
        ) as cursor:
            row = await cursor.fetchone()

        if row:
            total_sec, today_sec, last_date = row
            if last_date != today_str:
                today_sec = 0  # Reset jika sudah ganti hari (UTC)

            new_total = total_sec + seconds
            new_today = today_sec + seconds

            await db.execute(
                """
                UPDATE voice_stats 
                SET total_seconds = ?, today_seconds = ?, last_date = ? 
                WHERE user_id = ? AND guild_id = ?
                """,
                (new_total, new_today, today_str, user_id, guild_id),
            )
        else:
            await db.execute(
                """
                INSERT INTO voice_stats (user_id, guild_id, total_seconds, today_seconds, last_date)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, guild_id, seconds, seconds, today_str),
            )
        await db.commit()


async def add_voice_time_batch(entries: List[tuple]):
    """Menambahkan durasi voice ke banyak user sekaligus dalam 1 transaksi (Batch Update)."""
    if not entries:
        return

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    async with aiosqlite.connect(DB_PATH) as db:
        for user_id, guild_id, seconds in entries:
            if seconds <= 0:
                continue
            async with db.execute(
                "SELECT total_seconds, today_seconds, last_date FROM voice_stats WHERE user_id = ? AND guild_id = ?",
                (user_id, guild_id),
            ) as cursor:
                row = await cursor.fetchone()

            if row:
                total_sec, today_sec, last_date = row
                if last_date != today_str:
                    today_sec = 0

                new_total = total_sec + seconds
                new_today = today_sec + seconds

                await db.execute(
                    """
                    UPDATE voice_stats 
                    SET total_seconds = ?, today_seconds = ?, last_date = ? 
                    WHERE user_id = ? AND guild_id = ?
                    """,
                    (new_total, new_today, today_str, user_id, guild_id),
                )
            else:
                await db.execute(
                    """
                    INSERT INTO voice_stats (user_id, guild_id, total_seconds, today_seconds, last_date)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (user_id, guild_id, seconds, seconds, today_str),
                )
        await db.commit()


async def get_top_users(guild_id: int, limit: int = 10) -> List[tuple]:
    """Mengambil top member dengan durasi voice terbanyak di server."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT user_id, total_seconds, today_seconds 
            FROM voice_stats 
            WHERE guild_id = ? 
            ORDER BY total_seconds DESC 
            LIMIT ?
            """,
            (guild_id, limit),
        ) as cursor:
            return await cursor.fetchall()


async def get_user_stats(user_id: int, guild_id: int) -> Optional[Dict[str, Any]]:
    """Mengambil statistik waktu voice seorang member beserta peringkatnya."""
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT total_seconds, today_seconds, last_date FROM voice_stats WHERE user_id = ? AND guild_id = ?",
            (user_id, guild_id),
        ) as cursor:
            row = await cursor.fetchone()

        if not row:
            return None

        total_sec, today_sec, last_date = row
        if last_date != today_str:
            today_sec = 0

        # Hitung rank
        async with db.execute(
            "SELECT COUNT(*) FROM voice_stats WHERE guild_id = ? AND total_seconds > ?",
            (guild_id, total_sec),
        ) as cursor:
            count_row = await cursor.fetchone()
            rank = (count_row[0] if count_row else 0) + 1

        return {
            "total_seconds": total_sec,
            "today_seconds": today_sec,
            "rank": rank,
        }


async def reset_guild_stats(guild_id: int):
    """Mereset data voice stats untuk sebuah server."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM voice_stats WHERE guild_id = ?", (guild_id,))
        await db.commit()


# ─── Playlist CRUD ───────────────────────────────────────────────────
async def save_playlist(
    user_id: int, guild_id: int, name: str, tracks: List[Dict[str, Any]]
) -> bool:
    """Menyimpan playlist (INSERT OR REPLACE jika nama sudah ada)."""
    created_at = datetime.now(timezone.utc).isoformat()
    tracks_json = json.dumps(tracks, ensure_ascii=False)

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO playlists (user_id, guild_id, name, tracks, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, guild_id, name, tracks_json, created_at),
            )
            await db.commit()
        return True
    except Exception as e:
        logger.error(f"Gagal menyimpan playlist '{name}': {e}")
        return False


async def load_playlist(
    user_id: int, guild_id: int, name: str
) -> Optional[List[Dict[str, Any]]]:
    """Memuat data lagu dari playlist berdasarkan nama.
    Mencari milik user terlebih dahulu, jika tidak ada mencoba mencari playlist dengan nama sama di guild.
    """
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT tracks FROM playlists WHERE user_id = ? AND guild_id = ? AND name = ?",
                (user_id, guild_id, name),
            ) as cursor:
                row = await cursor.fetchone()

            # Fallback jika playlist tersimpan di server oleh member lain
            if not row:
                async with db.execute(
                    "SELECT tracks FROM playlists WHERE guild_id = ? AND LOWER(name) = LOWER(?) ORDER BY id DESC LIMIT 1",
                    (guild_id, name),
                ) as cursor:
                    row = await cursor.fetchone()

        if row:
            return json.loads(row[0])
        return None
    except Exception as e:
        logger.error(f"Gagal memuat playlist '{name}': {e}")
        return None


async def get_playlists(user_id: int, guild_id: int) -> List[Dict[str, Any]]:
    """Mengambil daftar semua playlist milik user atau yang tersedia di guild tertentu."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                """
                SELECT name, tracks, created_at FROM playlists 
                WHERE user_id = ? AND guild_id = ? 
                UNION
                SELECT name, tracks, created_at FROM playlists 
                WHERE guild_id = ?
                ORDER BY created_at DESC
                """,
                (user_id, guild_id, guild_id),
            ) as cursor:
                rows = await cursor.fetchall()

        results = []
        seen_names = set()
        for name, tracks_json, created_at in rows:
            if name in seen_names:
                continue
            seen_names.add(name)
            tracks = json.loads(tracks_json)
            results.append(
                {
                    "name": name,
                    "track_count": len(tracks),
                    "created_at": created_at,
                }
            )
        return results
    except Exception as e:
        logger.error(f"Gagal mengambil daftar playlist: {e}")
        return []


async def delete_playlist(user_id: int, guild_id: int, name: str) -> bool:
    """Menghapus playlist berdasarkan nama."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "DELETE FROM playlists WHERE user_id = ? AND guild_id = ? AND name = ?",
                (user_id, guild_id, name),
            )
            await db.commit()
            return cursor.rowcount > 0
    except Exception as e:
        logger.error(f"Gagal menghapus playlist '{name}': {e}")
        return False


# ─── 24/7 Voice Channel Persistent Settings ──────────────────────────
async def save_247_channel(guild_id: int, channel_id: int):
    """Menyimpan voice channel target untuk 24/7 stay di SQLite."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT OR REPLACE INTO voice_247 (guild_id, channel_id) VALUES (?, ?)",
                (guild_id, channel_id),
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Gagal menyimpan 24/7 voice channel: {e}")


async def remove_247_channel(guild_id: int):
    """Menghapus setting 24/7 stay untuk guild ini."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM voice_247 WHERE guild_id = ?", (guild_id,))
            await db.commit()
    except Exception as e:
        logger.error(f"Gagal menghapus 24/7 voice channel: {e}")


async def get_all_247_channels() -> Dict[int, int]:
    """Mengambil semua voice channel target 24/7 yang tersimpan."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT guild_id, channel_id FROM voice_247") as cursor:
                rows = await cursor.fetchall()
                return {row[0]: row[1] for row in rows}
    except Exception as e:
        logger.error(f"Gagal memuat 24/7 voice channels: {e}")
        return {}


# ─── Message Delete & Edit Log Settings + Persistent Cache ───────────
async def set_message_log_config(
    guild_id: int,
    log_channel_id: int,
    log_edits: bool = True,
    ignore_bots: bool = True,
    tag_on_delete: bool = True,
):
    """Menyimpan konfigurasi channel log hapus/edit pesan untuk server."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO message_log_settings
                (guild_id, log_channel_id, log_edits, ignore_bots, tag_on_delete)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    log_channel_id,
                    1 if log_edits else 0,
                    1 if ignore_bots else 0,
                    1 if tag_on_delete else 0,
                ),
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Gagal menyimpan message log config: {e}")


async def disable_message_log(guild_id: int) -> bool:
    """Menonaktifkan log hapus/edit pesan untuk server ini."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "DELETE FROM message_log_settings WHERE guild_id = ?", (guild_id,)
            )
            await db.commit()
            return cursor.rowcount > 0
    except Exception as e:
        logger.error(f"Gagal menonaktifkan message log: {e}")
        return False


async def get_all_message_log_configs() -> Dict[int, Dict[str, Any]]:
    """Mengambil seluruh konfigurasi log pesan semua server."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT guild_id, log_channel_id, log_edits, ignore_bots, COALESCE(tag_on_delete, 1) FROM message_log_settings"
            ) as cursor:
                rows = await cursor.fetchall()
                return {
                    row[0]: {
                        "guild_id": row[0],
                        "log_channel_id": row[1],
                        "log_edits": bool(row[2]),
                        "ignore_bots": bool(row[3]),
                        "tag_on_delete": bool(row[4]),
                    }
                    for row in rows
                }
    except Exception as e:
        logger.error(f"Gagal memuat message log configs: {e}")
        return {}


def _row_to_cached_msg(row: tuple) -> Dict[str, Any]:
    """Konversi baris SQLite message_cache menjadi dict terstruktur."""
    return {
        "message_id": row[0],
        "guild_id": row[1],
        "channel_id": row[2],
        "author_id": row[3],
        "author_name": row[4],
        "author_display_name": row[5],
        "author_avatar": row[6],
        "author_is_bot": bool(row[7]),
        "content": row[8] or "",
        "attachments": json.loads(row[9]) if row[9] else [],
        "stickers": json.loads(row[10]) if row[10] else [],
        "created_at": row[11],
    }


async def save_cached_message(msg_data: Dict[str, Any]):
    """Menyimpan metadata & isi pesan ke cache persisten SQLite."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO message_cache
                (message_id, guild_id, channel_id, author_id, author_name,
                 author_display_name, author_avatar, author_is_bot, content,
                 attachments_json, stickers_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_data["message_id"],
                    msg_data["guild_id"],
                    msg_data["channel_id"],
                    msg_data["author_id"],
                    msg_data["author_name"],
                    msg_data["author_display_name"],
                    msg_data.get("author_avatar"),
                    1 if msg_data.get("author_is_bot") else 0,
                    msg_data.get("content", ""),
                    json.dumps(msg_data.get("attachments", [])),
                    json.dumps(msg_data.get("stickers", [])),
                    msg_data["created_at"],
                ),
            )
            await db.commit()
    except Exception as e:
        logger.debug(f"Gagal menyimpan cached message {msg_data.get('message_id')}: {e}")


async def update_cached_message(message_id: int, new_content: str):
    """Memperbarui teks pesan di cache SQLite saat pesan diedit."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE message_cache SET content = ? WHERE message_id = ?",
                (new_content, message_id),
            )
            await db.commit()
    except Exception as e:
        logger.debug(f"Gagal memperbarui cached message {message_id}: {e}")


async def get_cached_message(message_id: int) -> Optional[Dict[str, Any]]:
    """Mengambil pesan dari cache SQLite berdasarkan ID pesan."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                """
                SELECT message_id, guild_id, channel_id, author_id, author_name,
                       author_display_name, author_avatar, author_is_bot, content,
                       attachments_json, stickers_json, created_at
                FROM message_cache WHERE message_id = ?
                """,
                (message_id,),
            ) as cursor:
                row = await cursor.fetchone()
                return _row_to_cached_msg(row) if row else None
    except Exception as e:
        logger.debug(f"Gagal membaca cached message {message_id}: {e}")
        return None


async def get_cached_messages_bulk(message_ids: List[int]) -> Dict[int, Dict[str, Any]]:
    """Mengambil banyak pesan sekaligus dari cache SQLite untuk log bulk delete."""
    if not message_ids:
        return {}
    try:
        placeholders = ",".join("?" for _ in message_ids)
        query = (
            "SELECT message_id, guild_id, channel_id, author_id, author_name, "
            "author_display_name, author_avatar, author_is_bot, content, "
            "attachments_json, stickers_json, created_at "
            f"FROM message_cache WHERE message_id IN ({placeholders})"
        )
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(query, tuple(message_ids)) as cursor:
                rows = await cursor.fetchall()
                return {row[0]: _row_to_cached_msg(row) for row in rows}
    except Exception as e:
        logger.debug(f"Gagal membaca bulk cached messages: {e}")
        return {}


async def delete_cached_messages(message_ids: List[int]):
    """Menghapus pesan dari cache SQLite setelah berhasil di-log."""
    if not message_ids:
        return
    try:
        placeholders = ",".join("?" for _ in message_ids)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                f"DELETE FROM message_cache WHERE message_id IN ({placeholders})",
                tuple(message_ids),
            )
            await db.commit()
    except Exception as e:
        logger.debug(f"Gagal menghapus cached messages: {e}")


async def prune_message_cache(max_rows: int = 5000):
    """Memangkas cache pesan lama agar ukuran database SQLite tetap ringan."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                DELETE FROM message_cache
                WHERE message_id NOT IN (
                    SELECT message_id FROM message_cache
                    ORDER BY created_at DESC LIMIT ?
                )
                """,
                (max_rows,),
            )
            await db.commit()
    except Exception as e:
        logger.debug(f"Gagal memangkas message cache: {e}")


# ─── Channel Mirroring via Webhook Settings ──────────────────────────
def _row_to_mirror_dict(row: tuple) -> Dict[str, Any]:
    """Konversi baris SQLite channel_mirrors menjadi dict konfigurasi."""
    return {
        "id": row[0],
        "source_guild_id": row[1],
        "source_channel_id": row[2],
        "target_guild_id": row[3],
        "target_channel_id": row[4],
        "webhook_url": row[5],
        "ignore_bots": bool(row[6]),
        "show_source": bool(row[7]),
        "enabled": bool(row[8]),
        "created_by": row[9],
    }


async def add_channel_mirror(
    source_guild_id: int,
    source_channel_id: int,
    target_guild_id: int,
    target_channel_id: int,
    webhook_url: str,
    ignore_bots: bool = True,
    show_source: bool = False,
    created_by: Optional[int] = None,
) -> Optional[int]:
    """Menambah atau memperbarui aturan mirror antar channel via Webhook."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO channel_mirrors
                (source_guild_id, source_channel_id, target_guild_id, target_channel_id,
                 webhook_url, ignore_bots, show_source, enabled, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(source_channel_id, target_channel_id) DO UPDATE SET
                    webhook_url = excluded.webhook_url,
                    ignore_bots = excluded.ignore_bots,
                    show_source = excluded.show_source,
                    enabled = 1,
                    created_by = excluded.created_by
                """,
                (
                    source_guild_id,
                    source_channel_id,
                    target_guild_id,
                    target_channel_id,
                    webhook_url,
                    1 if ignore_bots else 0,
                    1 if show_source else 0,
                    created_by,
                ),
            )
            await db.commit()
            async with db.execute(
                "SELECT id FROM channel_mirrors WHERE source_channel_id = ? AND target_channel_id = ?",
                (source_channel_id, target_channel_id),
            ) as cursor:
                row = await cursor.fetchone()
                return row[0] if row else None
    except Exception as e:
        logger.error(f"Gagal menyimpan channel mirror: {e}")
        return None


async def update_channel_mirror_webhook(mirror_id: int, new_webhook_url: str):
    """Memperbarui URL webhook jika dibuat ulang secara otomatis."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE channel_mirrors SET webhook_url = ? WHERE id = ?",
                (new_webhook_url, mirror_id),
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Gagal update webhook mirror #{mirror_id}: {e}")


async def set_channel_mirror_enabled(mirror_id: int, enabled: bool) -> bool:
    """Mengaktifkan atau menjeda aturan mirror berdasarkan ID."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "UPDATE channel_mirrors SET enabled = ? WHERE id = ?",
                (1 if enabled else 0, mirror_id),
            )
            await db.commit()
            return cursor.rowcount > 0
    except Exception as e:
        logger.error(f"Gagal toggle channel mirror #{mirror_id}: {e}")
        return False


async def remove_channel_mirror(mirror_id: int) -> bool:
    """Menghapus aturan mirror berdasarkan ID."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "DELETE FROM channel_mirrors WHERE id = ?", (mirror_id,)
            )
            await db.commit()
            return cursor.rowcount > 0
    except Exception as e:
        logger.error(f"Gagal menghapus channel mirror #{mirror_id}: {e}")
        return False


async def get_all_channel_mirrors() -> List[Dict[str, Any]]:
    """Mengambil seluruh aturan channel mirror yang tersimpan."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                """
                SELECT id, source_guild_id, source_channel_id, target_guild_id,
                       target_channel_id, webhook_url, ignore_bots, show_source,
                       enabled, created_by
                FROM channel_mirrors
                ORDER BY id ASC
                """
            ) as cursor:
                rows = await cursor.fetchall()
                return [_row_to_mirror_dict(row) for row in rows]
    except Exception as e:
        logger.error(f"Gagal memuat channel mirrors: {e}")
        return []


# ─── Voice Channel Duration & Session Log ────────────────────────────
async def set_voice_log_config(
    guild_id: int,
    log_channel_id: int,
    log_joins: bool = True,
    ignore_bots: bool = True,
    watch_all: bool = False,
    live_panel: bool = True,
):
    """Simpan atau perbarui konfigurasi log durasi voice untuk sebuah server."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO voice_log_settings (guild_id, log_channel_id, log_joins, ignore_bots, watch_all, live_panel)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                live_message_id = CASE
                    WHEN voice_log_settings.log_channel_id = excluded.log_channel_id THEN voice_log_settings.live_message_id
                    ELSE NULL
                END,
                log_channel_id = excluded.log_channel_id,
                log_joins = excluded.log_joins,
                ignore_bots = excluded.ignore_bots,
                watch_all = excluded.watch_all,
                live_panel = excluded.live_panel
            """,
            (
                guild_id,
                log_channel_id,
                1 if log_joins else 0,
                1 if ignore_bots else 0,
                1 if watch_all else 0,
                1 if live_panel else 0,
            ),
        )
        await db.commit()


async def update_voice_log_live_message(guild_id: int, message_id: Optional[int]):
    """Simpan ID pesan panel Live Monitor voice untuk sebuah server."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE voice_log_settings SET live_message_id = ? WHERE guild_id = ?",
                (message_id, guild_id),
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Gagal update live_message_id guild {guild_id}: {e}")


async def set_voice_log_live_panel(guild_id: int, enabled: bool):
    """Aktifkan atau nonaktifkan panel Live Monitor voice."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE voice_log_settings SET live_panel = ? WHERE guild_id = ?",
                (1 if enabled else 0, guild_id),
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Gagal mengubah status live_panel guild {guild_id}: {e}")


async def disable_voice_log(guild_id: int) -> bool:
    """Matikan konfigurasi log durasi voice & bersihkan sesi aktif server."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM voice_log_settings WHERE guild_id = ?", (guild_id,)
        )
        await db.execute(
            "DELETE FROM voice_active_sessions WHERE guild_id = ?", (guild_id,)
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_all_voice_log_configs() -> Dict[int, Dict[str, Any]]:
    """Memuat seluruh konfigurasi voice log saat startup."""
    result: Dict[int, Dict[str, Any]] = {}
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                """
                SELECT guild_id, log_channel_id, log_joins, ignore_bots,
                       watch_all, COALESCE(live_panel, 1), live_message_id
                FROM voice_log_settings
                """
            ) as cursor:
                for row in await cursor.fetchall():
                    result[row[0]] = {
                        "guild_id": row[0],
                        "log_channel_id": row[1],
                        "log_joins": bool(row[2]),
                        "ignore_bots": bool(row[3]),
                        "watch_all": bool(row[4]),
                        "live_panel": bool(row[5]),
                        "live_message_id": row[6],
                    }
    except Exception as e:
        logger.error(f"Gagal memuat voice log configs: {e}")
    return result


async def add_voice_log_target(guild_id: int, voice_channel_id: int):
    """Tambahkan voice channel ke daftar channel yang dipantau log durasinya."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO voice_log_targets (guild_id, voice_channel_id) VALUES (?, ?)",
            (guild_id, voice_channel_id),
        )
        await db.commit()


async def remove_voice_log_target(guild_id: int, voice_channel_id: int) -> bool:
    """Hapus voice channel dari daftar pemantauan."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM voice_log_targets WHERE guild_id = ? AND voice_channel_id = ?",
            (guild_id, voice_channel_id),
        )
        await db.execute(
            "DELETE FROM voice_active_sessions WHERE guild_id = ? AND voice_channel_id = ?",
            (guild_id, voice_channel_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_all_voice_log_targets() -> Dict[int, set]:
    """Memuat daftar voice channel yang dipantau per server."""
    result: Dict[int, set] = {}
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT guild_id, voice_channel_id FROM voice_log_targets"
            ) as cursor:
                for gid, vcid in await cursor.fetchall():
                    result.setdefault(gid, set()).add(vcid)
    except Exception as e:
        logger.error(f"Gagal memuat voice log targets: {e}")
    return result


async def upsert_voice_active_session(
    guild_id: int, voice_channel_id: int, user_id: int, joined_at: float
):
    """Simpan waktu masuk member ke voice channel agar tahan restart bot."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO voice_active_sessions (guild_id, voice_channel_id, user_id, joined_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, voice_channel_id, user_id) DO UPDATE SET
                    joined_at = excluded.joined_at
                """,
                (guild_id, voice_channel_id, user_id, joined_at),
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Gagal menyimpan sesi aktif voice: {e}")


async def remove_voice_active_session(
    guild_id: int, voice_channel_id: int, user_id: int
):
    """Hapus sesi aktif member saat meninggalkan voice channel."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "DELETE FROM voice_active_sessions WHERE guild_id = ? AND voice_channel_id = ? AND user_id = ?",
                (guild_id, voice_channel_id, user_id),
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Gagal menghapus sesi aktif voice: {e}")


async def get_all_voice_active_sessions() -> Dict[tuple, float]:
    """Memuat seluruh sesi aktif voice yang tersimpan saat startup."""
    sessions: Dict[tuple, float] = {}
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT guild_id, voice_channel_id, user_id, joined_at FROM voice_active_sessions"
            ) as cursor:
                for gid, vcid, uid, joined_at in await cursor.fetchall():
                    sessions[(gid, vcid, uid)] = float(joined_at)
    except Exception as e:
        logger.error(f"Gagal memuat sesi aktif voice: {e}")
    return sessions


async def record_voice_session_history(
    guild_id: int,
    voice_channel_id: int,
    user_id: int,
    joined_at: float,
    left_at: float,
    duration_seconds: int,
):
    """Simpan riwayat sesi voice yang sudah selesai ke SQLite."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO voice_session_history
                (guild_id, voice_channel_id, user_id, joined_at, left_at, duration_seconds)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (guild_id, voice_channel_id, user_id, joined_at, left_at, max(0, duration_seconds)),
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Gagal mencatat riwayat sesi voice: {e}")


async def get_user_channel_voice_summary(
    guild_id: int, voice_channel_id: int, user_id: int
) -> Dict[str, int]:
    """Ambil ringkasan total durasi & jumlah sesi seorang member pada voice channel tertentu."""
    try:
        now = datetime.now(timezone.utc)
        day_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc).timestamp()
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                """
                SELECT
                    COALESCE(SUM(duration_seconds), 0),
                    COUNT(*),
                    COALESCE(SUM(CASE WHEN left_at >= ? THEN duration_seconds ELSE 0 END), 0)
                FROM voice_session_history
                WHERE guild_id = ? AND voice_channel_id = ? AND user_id = ?
                """,
                (day_start, guild_id, voice_channel_id, user_id),
            ) as cursor:
                row = await cursor.fetchone()
                return {
                    "total_seconds": int(row[0] or 0),
                    "session_count": int(row[1] or 0),
                    "today_seconds": int(row[2] or 0),
                }
    except Exception as e:
        logger.error(f"Gagal mengambil ringkasan voice channel user: {e}")
        return {"total_seconds": 0, "session_count": 0, "today_seconds": 0}


async def get_voice_channel_leaderboard(
    guild_id: int, voice_channel_id: Optional[int] = None, limit: int = 10
) -> List[tuple]:
    """Ambil peringkat durasi member pada voice channel tertentu atau seluruh channel terpantau."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            if voice_channel_id is not None:
                query = """
                    SELECT user_id, SUM(duration_seconds) AS total_sec, COUNT(*) AS sessions
                    FROM voice_session_history
                    WHERE guild_id = ? AND voice_channel_id = ?
                    GROUP BY user_id
                    ORDER BY total_sec DESC
                    LIMIT ?
                """
                params = (guild_id, voice_channel_id, limit)
            else:
                query = """
                    SELECT user_id, SUM(duration_seconds) AS total_sec, COUNT(*) AS sessions
                    FROM voice_session_history
                    WHERE guild_id = ?
                    GROUP BY user_id
                    ORDER BY total_sec DESC
                    LIMIT ?
                """
                params = (guild_id, limit)
            async with db.execute(query, params) as cursor:
                return await cursor.fetchall()
    except Exception as e:
        logger.error(f"Gagal mengambil leaderboard voice channel: {e}")
        return []


async def get_voice_session_history(
    guild_id: int,
    voice_channel_id: Optional[int] = None,
    user_id: Optional[int] = None,
    limit: int = 15,
) -> List[Dict[str, Any]]:
    """Ambil daftar riwayat sesi naik-turun voice terbaru."""
    try:
        conditions = ["guild_id = ?"]
        params: list = [guild_id]
        if voice_channel_id is not None:
            conditions.append("voice_channel_id = ?")
            params.append(voice_channel_id)
        if user_id is not None:
            conditions.append("user_id = ?")
            params.append(user_id)
        params.append(limit)
        where_sql = " AND ".join(conditions)
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                f"""
                SELECT user_id, voice_channel_id, joined_at, left_at, duration_seconds
                FROM voice_session_history
                WHERE {where_sql}
                ORDER BY left_at DESC
                LIMIT ?
                """,
                tuple(params),
            ) as cursor:
                rows = await cursor.fetchall()
                return [
                    {
                        "user_id": r[0],
                        "voice_channel_id": r[1],
                        "joined_at": float(r[2]),
                        "left_at": float(r[3]),
                        "duration_seconds": int(r[4]),
                    }
                    for r in rows
                ]
    except Exception as e:
        logger.error(f"Gagal mengambil riwayat voice session: {e}")
        return []



