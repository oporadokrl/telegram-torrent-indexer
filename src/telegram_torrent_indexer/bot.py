"""Telegram bot handlers and UI formatting for the torrent indexer."""

from __future__ import annotations

import hashlib
import html
import logging
import re
from collections import OrderedDict
from pathlib import Path
from typing import Final

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputTextMessageContent,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

from .config import Settings
from .database import TorrentDatabase, TorrentRecord
from .recommender import TorrentRecommender
from .torrent_parser import TorrentParseError, format_size, parse_magnet_link, parse_torrent_bytes

logger = logging.getLogger(__name__)

_MAGNET_RE: Final = re.compile(r"magnet:\?[^\s]+", re.IGNORECASE)
_HASHTAG_RE: Final = re.compile(r"#([\w\-]+)", re.UNICODE)
_MAX_QUERY_CACHE: Final = 500
_FILES_PER_PAGE: Final = 15


class BotApp:
    """Encapsulates bot state, database access, and Telegram handlers."""

    def __init__(self, settings: Settings, db: TorrentDatabase) -> None:
        self.settings = settings
        self.db = db
        self.recommender = TorrentRecommender(db)
        self.settings.torrents_dir.mkdir(parents=True, exist_ok=True)
        self.settings.covers_dir.mkdir(parents=True, exist_ok=True)
        self._query_cache: OrderedDict[str, str] = OrderedDict()

    def _remember_query(self, query: str) -> str:
        key = hashlib.blake2b(query.encode("utf-8"), digest_size=4).hexdigest()
        if key in self._query_cache:
            self._query_cache.move_to_end(key)
        else:
            self._query_cache[key] = query
            if len(self._query_cache) > _MAX_QUERY_CACHE:
                self._query_cache.popitem(last=False)
        return key

    def _is_chat_allowed(self, update: Update) -> bool:
        if not self.settings.allowed_chat_ids:
            return True
        chat = update.effective_chat
        return chat is not None and chat.id in self.settings.allowed_chat_ids

    def _is_admin(self, user_id: int | None) -> bool:
        if not self.settings.admin_ids:
            return False
        return user_id is not None and user_id in self.settings.admin_ids

    def _can_modify(self, user_id: int | None, record: TorrentRecord) -> bool:
        if not self.settings.admin_ids:
            return True
        if self._is_admin(user_id):
            return True
        return user_id is not None and record.indexed_by_user_id == user_id

    @staticmethod
    def _format_summary(record: TorrentRecord, *, prefix: str = "") -> str:
        name = html.escape(record.name)
        size_str = format_size(record.total_size) if record.total_size > 0 else "Desconhecido"
        tags_str = ", ".join(f"#{html.escape(t)}" for t in record.tags) if record.tags else "—"
        lines = []
        if prefix:
            lines.append(prefix)
            lines.append("")
        lines.extend(
            [
                f"📦 <b>{name}</b>",
                f"🆔 <b>ID:</b> <code>{record.id}</code>",
                f"💾 <b>Tamanho:</b> {size_str} ({record.file_count} arquivo(s))",
                f"🔑 <b>Info Hash:</b> <code>{record.info_hash}</code>",
                f"🏷️ <b>Tags:</b> {tags_str}",
                f"📡 <b>Trackers:</b> {len(record.trackers)}",
            ]
        )
        if record.comment:
            snippet = record.comment[:200] + ("..." if len(record.comment) > 200 else "")
            lines.append(f"💬 <b>Comentário:</b> {html.escape(snippet)}")
        if record.is_private:
            lines.append("🔒 <b>Privado:</b> Sim")
        return "\n".join(lines)

    @staticmethod
    def _detail_keyboard(record: TorrentRecord) -> InlineKeyboardMarkup:
        row1 = [InlineKeyboardButton("🧲 Magnet", callback_data=f"m:{record.id}")]
        if record.torrent_file_path or record.telegram_file_id:
            row1.append(InlineKeyboardButton("📥 Baixar .torrent", callback_data=f"d:{record.id}"))
        buttons = [row1]
        if record.files:
            buttons.append(
                [InlineKeyboardButton(f"📁 Arquivos ({record.file_count})", callback_data=f"f:{record.id}:0")]
            )
        return InlineKeyboardMarkup(buttons)

    def _list_keyboard(
        self,
        records: list[TorrentRecord],
        *,
        mode: str,
        offset: int,
        total: int,
        query_key: str = "",
    ) -> InlineKeyboardMarkup:
        rows: list[list[InlineKeyboardButton]] = []
        item_buttons = [
            InlineKeyboardButton(f"#{rec.id}", callback_data=f"v:{rec.id}")
            for rec in records
        ]
        if item_buttons:
            rows.append(item_buttons)

        nav: list[InlineKeyboardButton] = []
        page_size = self.settings.page_size
        if offset > 0:
            prev_offset = max(0, offset - page_size)
            cb = f"p:{mode}:{prev_offset}:{query_key}" if query_key else f"p:{mode}:{prev_offset}"
            nav.append(InlineKeyboardButton("⬅️ Anterior", callback_data=cb))
        if offset + page_size < total:
            next_offset = offset + page_size
            cb = f"p:{mode}:{next_offset}:{query_key}" if query_key else f"p:{mode}:{next_offset}"
            nav.append(InlineKeyboardButton("Próxima ➡️", callback_data=cb))
        if nav:
            rows.append(nav)
        return InlineKeyboardMarkup(rows)

    @staticmethod
    def _format_list_message(
        title: str,
        records: list[TorrentRecord],
        *,
        offset: int,
        total: int,
        page_size: int,
    ) -> str:
        if not records:
            return f"{title}\n\nNenhum torrent encontrado."
        current_page = (offset // page_size) + 1
        total_pages = max(1, (total + page_size - 1) // page_size)
        lines = [f"{title} — <b>{total}</b> resultado(s) (pág. {current_page}/{total_pages})\n"]
        for rec in records:
            size_str = format_size(rec.total_size) if rec.total_size > 0 else "—"
            tags_str = f" · {' '.join('#' + html.escape(t) for t in rec.tags)}" if rec.tags else ""
            lines.append(
                f"• <code>#{rec.id}</code> <b>{html.escape(rec.name)}</b>\n"
                f"  💾 {size_str} · 📄 {rec.file_count} arq.{tags_str}"
            )
        lines.append("\nToque em um botão <code>#ID</code> abaixo para ver detalhes, magnet e download.")
        return "\n".join(lines)

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        text = (
            "🏴‍☠️ <b>Indexador de Torrents</b>\n\n"
            "Envie um arquivo <code>.torrent</code> (ou um link <code>magnet:?</code>) para indexar automaticamente.\n"
            "Você também pode enviar qualquer termo no privado para buscar no índice.\n\n"
            "<b>Comandos disponíveis:</b>\n"
            "• /buscar <code>&lt;termo&gt;</code> — Buscar torrents no índice\n"
            "• /recentes — Listar os últimos torrents indexados\n"
            "• /recomendar — Recomendações baseadas no seu histórico\n"
            "• /historico — Ver seus últimos torrents baixados\n"
            "• /info <code>&lt;id&gt;</code> — Ver detalhes de um torrent\n"
            "• /capa <code>&lt;id&gt;</code> — Definir capa (envie ou responda a uma foto)\n"
            "• /tag <code>&lt;id&gt; &lt;tags&gt;</code> — Adicionar tags a um torrent\n"
            "• /deletar <code>&lt;id&gt;</code> — Remover torrent do índice\n"
            "• /stats — Ver estatísticas do índice\n"
            "• /importar <code>&lt;pasta&gt;</code> — Importar arquivos .torrent locais (admin)\n"
            "• /help — Mostrar esta ajuda"
        )
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)

    async def cmd_recommend(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        user = update.effective_user
        if user is None:
            return

        recs = self.recommender.recommend_for_user(user.id, limit=self.settings.page_size)
        if not recs:
            await update.effective_message.reply_text(
                "✨ Ainda não há outros torrents disponíveis para recomendar."
            )
            return

        history = self.db.get_user_download_history(user.id, limit=1)
        header = (
            "✨ <b>Recomendados para você</b> (baseado no que você baixou)\n"
            if history
            else "✨ <b>Sugestões do índice</b> (baixe alguns torrents para personalizar)\n"
        )
        lines = [header]
        records: list[TorrentRecord] = []
        for rec_item in recs:
            rec = rec_item.record
            records.append(rec)
            size_str = format_size(rec.total_size) if rec.total_size > 0 else "—"
            score_str = f" · 🎯 {int(round(rec_item.score * 100))}%" if rec_item.score > 0 else ""
            reasons_str = html.escape(" | ".join(rec_item.reasons))
            lines.append(
                f"• <code>#{rec.id}</code> <b>{html.escape(rec.name)}</b>\n"
                f"  💾 {size_str}{score_str}\n"
                f"  💡 <i>{reasons_str}</i>"
            )
        lines.append("\nToque em um botão <code>#ID</code> abaixo para ver detalhes e baixar.")
        buttons = [[InlineKeyboardButton(f"#{r.id}", callback_data=f"v:{r.id}") for r in records]]
        await update.effective_message.reply_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    async def cmd_history(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        user = update.effective_user
        if user is None:
            return

        history = self.db.get_user_download_history(user.id, limit=self.settings.page_size)
        if not history:
            await update.effective_message.reply_text(
                "📜 Você ainda não baixou nenhum torrent por aqui."
            )
            return

        lines = ["📜 <b>Seu histórico de downloads</b>\n"]
        for rec in history:
            size_str = format_size(rec.total_size) if rec.total_size > 0 else "—"
            lines.append(f"• <code>#{rec.id}</code> <b>{html.escape(rec.name)}</b> ({size_str})")
        buttons = [[InlineKeyboardButton(f"#{r.id}", callback_data=f"v:{r.id}") for r in history]]
        await update.effective_message.reply_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    async def handle_torrent_document(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update):
            return
        message = update.effective_message
        if message is None or message.document is None:
            return

        doc = message.document
        filename = (doc.file_name or "").lower()
        is_torrent = filename.endswith(".torrent") or doc.mime_type == "application/x-bittorrent"
        if not is_torrent:
            return

        if doc.file_size and doc.file_size > self.settings.max_torrent_size_bytes:
            max_mb = self.settings.max_torrent_size_bytes // (1024 * 1024)
            await message.reply_text(f"❌ Arquivo muito grande. Limite máximo: {max_mb} MB.")
            return

        tg_file = await doc.get_file()
        raw_bytes = bytes(await tg_file.download_as_bytearray())

        try:
            metadata = parse_torrent_bytes(raw_bytes)
        except TorrentParseError as exc:
            await message.reply_text(f"❌ Não foi possível ler o arquivo .torrent: {exc}")
            return

        target_path = self.settings.torrents_dir / f"{metadata.info_hash}.torrent"
        if not target_path.exists():
            target_path.write_bytes(raw_bytes)

        tags = _HASHTAG_RE.findall(message.caption or "")
        user = update.effective_user
        record, is_new = self.db.upsert_torrent(
            metadata,
            torrent_file_path=str(target_path),
            telegram_file_id=doc.file_id,
            tags=tags,
            indexed_by_user_id=user.id if user else None,
            indexed_by_username=user.username if user else None,
            source_chat_id=message.chat_id,
        )

        status = "✅ <b>Torrent indexado!</b>" if is_new else "♻️ <b>Torrent já existia — metadados atualizados!</b>"
        await message.reply_text(
            self._format_summary(record, prefix=status),
            parse_mode=ParseMode.HTML,
            reply_markup=self._detail_keyboard(record),
        )

    async def _index_magnet(self, update: Update, magnet_uri: str, extra_tags: list[str] | None = None) -> None:
        message = update.effective_message
        if message is None:
            return
        try:
            metadata = parse_magnet_link(magnet_uri)
        except TorrentParseError as exc:
            await message.reply_text(f"❌ Link magnet inválido: {exc}")
            return

        user = update.effective_user
        record, is_new = self.db.upsert_torrent(
            metadata,
            tags=extra_tags,
            indexed_by_user_id=user.id if user else None,
            indexed_by_username=user.username if user else None,
            source_chat_id=message.chat_id,
        )
        status = "✅ <b>Magnet indexado!</b>" if is_new else "♻️ <b>Magnet já existia — atualizado!</b>"
        await message.reply_text(
            self._format_summary(record, prefix=status),
            parse_mode=ParseMode.HTML,
            reply_markup=self._detail_keyboard(record),
        )

    async def cmd_search(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        query = " ".join(context.args).strip()
        if not query:
            await update.effective_message.reply_text("Uso: /buscar <termo>")
            return
        await self._send_search_results(update.effective_message, query, offset=0)

    async def _send_search_results(self, message, query: str, offset: int) -> None:
        records, total = self.db.search(query, limit=self.settings.page_size, offset=offset)
        query_key = self._remember_query(query)
        title = f"🔍 <b>Busca:</b> <code>{html.escape(query)}</code>"
        text = self._format_list_message(
            title,
            records,
            offset=offset,
            total=total,
            page_size=self.settings.page_size,
        )
        markup = self._list_keyboard(
            records,
            mode="s",
            offset=offset,
            total=total,
            query_key=query_key,
        )
        await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)

    async def cmd_recent(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        records, total = self.db.list_recent(limit=self.settings.page_size, offset=0)
        text = self._format_list_message(
            "🕒 <b>Torrents recentes</b>",
            records,
            offset=0,
            total=total,
            page_size=self.settings.page_size,
        )
        markup = self._list_keyboard(records, mode="r", offset=0, total=total)
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)

    async def _send_torrent_details(
        self,
        message,
        record: TorrentRecord,
        *,
        prefix: str = "",
    ) -> None:
        summary = self._format_summary(record, prefix=prefix)
        markup = self._detail_keyboard(record)
        has_file_id = bool(record.cover_file_id)
        has_local_cover = bool(record.cover_path and Path(record.cover_path).is_file())

        if has_file_id or has_local_cover:
            caption = summary if len(summary) <= 1024 else None
            if has_file_id:
                await message.reply_photo(
                    photo=record.cover_file_id,
                    caption=caption,
                    parse_mode=ParseMode.HTML if caption else None,
                    reply_markup=markup if caption else None,
                )
            else:
                assert record.cover_path is not None
                with Path(record.cover_path).open("rb") as fh:
                    await message.reply_photo(
                        photo=fh,
                        caption=caption,
                        parse_mode=ParseMode.HTML if caption else None,
                        reply_markup=markup if caption else None,
                    )
            if caption is None:
                await message.reply_text(summary, parse_mode=ParseMode.HTML, reply_markup=markup)
            return

        await message.reply_text(summary, parse_mode=ParseMode.HTML, reply_markup=markup)

    async def cmd_info(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        if not context.args or not context.args[0].isdigit():
            await update.effective_message.reply_text("Uso: /info <id>")
            return
        torrent_id = int(context.args[0])
        record = self.db.get_torrent(torrent_id)
        if record is None:
            await update.effective_message.reply_text("❌ Torrent não encontrado.")
            return
        await self._send_torrent_details(update.effective_message, record)

    async def _attach_cover_from_message(
        self,
        update: Update,
        torrent_id: int,
        photo_message,
    ) -> None:
        message = update.effective_message
        if message is None:
            return
        record = self.db.get_torrent(torrent_id)
        if record is None:
            await message.reply_text("❌ Torrent não encontrado.")
            return
        user_id = update.effective_user.id if update.effective_user else None
        if not self._can_modify(user_id, record):
            await message.reply_text("⛔ Sem permissão para editar este torrent.")
            return

        if not getattr(photo_message, "photo", None):
            await message.reply_text(
                "❌ Nenhuma foto encontrada. Envie uma foto com legenda <code>/capa &lt;id&gt;</code> "
                "ou responda a uma foto com <code>/capa &lt;id&gt;</code>.",
                parse_mode=ParseMode.HTML,
            )
            return

        best_photo = photo_message.photo[-1]
        tg_file = await best_photo.get_file()
        raw_bytes = bytes(await tg_file.download_as_bytearray())
        dest = self.settings.covers_dir / f"{record.info_hash}.jpg"
        dest.write_bytes(raw_bytes)

        updated = self.db.set_cover(
            torrent_id,
            cover_file_id=best_photo.file_id,
            cover_path=str(dest),
        )
        assert updated is not None
        await self._send_torrent_details(
            message,
            updated,
            prefix="🖼️ <b>Capa atualizada!</b>",
        )

    async def cmd_cover(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        if not context.args or not context.args[0].isdigit():
            await update.effective_message.reply_text(
                "Uso: responda a uma foto com <code>/capa &lt;id&gt;</code> ou envie uma foto com a legenda <code>/capa &lt;id&gt;</code>.",
                parse_mode=ParseMode.HTML,
            )
            return
        torrent_id = int(context.args[0])
        target_msg = update.effective_message.reply_to_message or update.effective_message
        await self._attach_cover_from_message(update, torrent_id, target_msg)

    async def handle_photo_cover(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        caption = (update.effective_message.caption or "").strip()
        match = re.match(r"^/(?:capa|cover)(?:@\w+)?\s+(\d+)\b", caption, re.IGNORECASE)
        if not match:
            await update.effective_message.reply_text(
                "Uso: envie a foto com legenda <code>/capa &lt;id&gt;</code>.",
                parse_mode=ParseMode.HTML,
            )
            return
        await self._attach_cover_from_message(update, int(match.group(1)), update.effective_message)

    async def cmd_tag(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        if len(context.args) < 2 or not context.args[0].isdigit():
            await update.effective_message.reply_text("Uso: /tag <id> <tag1> [tag2...]")
            return
        torrent_id = int(context.args[0])
        record = self.db.get_torrent(torrent_id)
        if record is None:
            await update.effective_message.reply_text("❌ Torrent não encontrado.")
            return
        user_id = update.effective_user.id if update.effective_user else None
        if not self._can_modify(user_id, record):
            await update.effective_message.reply_text("⛔ Sem permissão para editar este torrent.")
            return

        raw_tags = " ".join(context.args[1:])
        tags = [t.lstrip("#").strip() for t in re.split(r"[\s,]+", raw_tags) if t.strip()]
        updated = self.db.add_tags(torrent_id, tags)
        assert updated is not None
        await update.effective_message.reply_text(
            self._format_summary(updated, prefix="🏷️ <b>Tags atualizadas!</b>"),
            parse_mode=ParseMode.HTML,
            reply_markup=self._detail_keyboard(updated),
        )

    async def cmd_delete(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        if not context.args or not context.args[0].isdigit():
            await update.effective_message.reply_text("Uso: /deletar <id>")
            return
        torrent_id = int(context.args[0])
        record = self.db.get_torrent(torrent_id)
        if record is None:
            await update.effective_message.reply_text("❌ Torrent não encontrado.")
            return
        user_id = update.effective_user.id if update.effective_user else None
        if not self._can_modify(user_id, record):
            await update.effective_message.reply_text("⛔ Sem permissão para remover este torrent.")
            return

        self.db.delete_torrent(torrent_id)
        if record.torrent_file_path:
            Path(record.torrent_file_path).unlink(missing_ok=True)
        if record.cover_path:
            Path(record.cover_path).unlink(missing_ok=True)
        await update.effective_message.reply_text(
            f"🗑️ Torrent <code>#{torrent_id}</code> (<b>{html.escape(record.name)}</b>) removido do índice.",
            parse_mode=ParseMode.HTML,
        )

    async def cmd_stats(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        stats = self.db.get_stats()
        text = (
            "📊 <b>Estatísticas do Índice</b>\n\n"
            f"• <b>Torrents indexados:</b> {stats.total_torrents}\n"
            f"• <b>Com arquivo .torrent:</b> {stats.with_torrent_file}\n"
            f"• <b>Total de arquivos:</b> {stats.total_files}\n"
            f"• <b>Tamanho total indexado:</b> {format_size(stats.total_size_bytes)}"
        )
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)

    async def cmd_recommend(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        user = update.effective_user
        if user is None:
            return

        recs = self.recommender.recommend_for_user(user.id, limit=self.settings.page_size)
        if not recs:
            await update.effective_message.reply_text(
                "✨ Ainda não há outros torrents disponíveis para recomendar."
            )
            return

        history = self.db.get_user_download_history(user.id, limit=1)
        header = (
            "✨ <b>Recomendados para você</b> (baseado no que você baixou)\n"
            if history
            else "✨ <b>Sugestões do índice</b> (baixe alguns torrents para personalizar)\n"
        )
        lines = [header]
        records: list[TorrentRecord] = []
        for rec_item in recs:
            rec = rec_item.record
            records.append(rec)
            size_str = format_size(rec.total_size) if rec.total_size > 0 else "—"
            score_str = f" · 🎯 {int(round(rec_item.score * 100))}%" if rec_item.score > 0 else ""
            reasons_str = html.escape(" | ".join(rec_item.reasons))
            lines.append(
                f"• <code>#{rec.id}</code> <b>{html.escape(rec.name)}</b>\n"
                f"  💾 {size_str}{score_str}\n"
                f"  💡 <i>{reasons_str}</i>"
            )
        lines.append("\nToque em um botão <code>#ID</code> abaixo para ver detalhes e baixar.")
        buttons = [[InlineKeyboardButton(f"#{r.id}", callback_data=f"v:{r.id}") for r in records]]
        await update.effective_message.reply_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    async def cmd_history(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        user = update.effective_user
        if user is None:
            return

        history = self.db.get_user_download_history(user.id, limit=self.settings.page_size)
        if not history:
            await update.effective_message.reply_text(
                "📜 Você ainda não baixou nenhum torrent por aqui."
            )
            return

        lines = ["📜 <b>Seu histórico de downloads</b>\n"]
        for rec in history:
            size_str = format_size(rec.total_size) if rec.total_size > 0 else "—"
            lines.append(f"• <code>#{rec.id}</code> <b>{html.escape(rec.name)}</b> ({size_str})")
        buttons = [[InlineKeyboardButton(f"#{r.id}", callback_data=f"v:{r.id}") for r in history]]
        await update.effective_message.reply_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    async def cmd_import(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        user_id = update.effective_user.id if update.effective_user else None
        if self.settings.admin_ids and not self._is_admin(user_id):
            await update.effective_message.reply_text("⛔ Comando restrito a administradores.")
            return
        if not context.args:
            await update.effective_message.reply_text("Uso: /importar <caminho_da_pasta>")
            return

        folder = Path(" ".join(context.args).strip()).expanduser()
        if not folder.is_dir():
            await update.effective_message.reply_text("❌ Pasta não encontrada.")
            return

        added = 0
        updated = 0
        failed = 0
        for file_path in sorted(folder.rglob("*.torrent")):
            try:
                raw_bytes = file_path.read_bytes()
                metadata = parse_torrent_bytes(raw_bytes)
                dest = self.settings.torrents_dir / f"{metadata.info_hash}.torrent"
                if not dest.exists():
                    dest.write_bytes(raw_bytes)
                _, is_new = self.db.upsert_torrent(
                    metadata,
                    torrent_file_path=str(dest),
                    indexed_by_user_id=user_id,
                    indexed_by_username=update.effective_user.username if update.effective_user else None,
                    source_chat_id=update.effective_message.chat_id,
                )
                if is_new:
                    added += 1
                else:
                    updated += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("Falha ao importar %s: %s", file_path, exc)
                failed += 1

        await update.effective_message.reply_text(
            f"📥 <b>Importação concluída</b>\n"
            f"• Novos: <b>{added}</b>\n"
            f"• Atualizados: <b>{updated}</b>\n"
            f"• Falhas: <b>{failed}</b>",
            parse_mode=ParseMode.HTML,
        )

    async def handle_text_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_chat_allowed(update) or update.effective_message is None:
            return
        text = (update.effective_message.text or "").strip()
        if not text:
            return

        magnet_match = _MAGNET_RE.search(text)
        if magnet_match:
            tags = _HASHTAG_RE.findall(text)
            await self._index_magnet(update, magnet_match.group(0), extra_tags=tags)
            return

        if update.effective_chat and update.effective_chat.type == "private":
            await self._send_search_results(update.effective_message, text, offset=0)

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or query.data is None:
            return
        await query.answer()

        parts = query.data.split(":")
        action = parts[0]

        if action == "v" and len(parts) == 2 and parts[1].isdigit():
            record = self.db.get_torrent(int(parts[1]))
            if record is None or query.message is None:
                await query.answer("Torrent não encontrado.", show_alert=True)
                return
            await self._send_torrent_details(query.message, record)
            return

        if action == "m" and len(parts) == 2 and parts[1].isdigit():
            record = self.db.get_torrent(int(parts[1]))
            if record is None or query.message is None:
                return
            if query.from_user is not None:
                self.db.record_download(query.from_user.id, record.id, action="magnet")
            await query.message.reply_text(
                f"🧲 <b>Magnet — {html.escape(record.name)}</b>\n\n<code>{html.escape(record.magnet_link)}</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        if action == "d" and len(parts) == 2 and parts[1].isdigit():
            record = self.db.get_torrent(int(parts[1]))
            if record is None or query.message is None:
                return
            if record.telegram_file_id:
                if query.from_user is not None:
                    self.db.record_download(query.from_user.id, record.id, action="torrent")
                await query.message.reply_document(
                    document=record.telegram_file_id,
                    caption=f"📦 {record.name}",
                )
                return
            if record.torrent_file_path and Path(record.torrent_file_path).is_file():
                if query.from_user is not None:
                    self.db.record_download(query.from_user.id, record.id, action="torrent")
                with Path(record.torrent_file_path).open("rb") as fh:
                    await query.message.reply_document(
                        document=fh,
                        filename=f"{record.name}.torrent",
                        caption=f"📦 {record.name}",
                    )
                return
            await query.message.reply_text("❌ Arquivo .torrent não disponível; use o link magnet.")
            return

        if action == "f" and len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            record = self.db.get_torrent(int(parts[1]))
            if record is None or query.message is None:
                return
            page = int(parts[2])
            start = page * _FILES_PER_PAGE
            chunk = record.files[start : start + _FILES_PER_PAGE]
            if not chunk:
                return
            total_pages = max(1, (len(record.files) + _FILES_PER_PAGE - 1) // _FILES_PER_PAGE)
            lines = [
                f"📁 <b>Arquivos de {html.escape(record.name)}</b> (pág. {page + 1}/{total_pages})\n"
            ]
            for entry in chunk:
                lines.append(f"• <code>{html.escape(entry.path)}</code> ({format_size(entry.size)})")
            nav: list[InlineKeyboardButton] = []
            if page > 0:
                nav.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"f:{record.id}:{page - 1}"))
            if start + _FILES_PER_PAGE < len(record.files):
                nav.append(InlineKeyboardButton("Próxima ➡️", callback_data=f"f:{record.id}:{page + 1}"))
            markup = InlineKeyboardMarkup([nav]) if nav else None
            await query.message.edit_text(
                "\n".join(lines),
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
            return

        if action == "p" and len(parts) >= 3 and parts[2].isdigit():
            mode = parts[1]
            offset = int(parts[2])
            if mode == "r":
                records, total = self.db.list_recent(limit=self.settings.page_size, offset=offset)
                text = self._format_list_message(
                    "🕒 <b>Torrents recentes</b>",
                    records,
                    offset=offset,
                    total=total,
                    page_size=self.settings.page_size,
                )
                markup = self._list_keyboard(records, mode="r", offset=offset, total=total)
                if query.message is not None:
                    await query.message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
            elif mode == "s" and len(parts) == 4:
                query_key = parts[3]
                search_term = self._query_cache.get(query_key)
                if not search_term:
                    await query.answer("Busca expirada. Envie /buscar novamente.", show_alert=True)
                    return
                records, total = self.db.search(search_term, limit=self.settings.page_size, offset=offset)
                text = self._format_list_message(
                    f"🔍 <b>Busca:</b> <code>{html.escape(search_term)}</code>",
                    records,
                    offset=offset,
                    total=total,
                    page_size=self.settings.page_size,
                )
                markup = self._list_keyboard(
                    records,
                    mode="s",
                    offset=offset,
                    total=total,
                    query_key=query_key,
                )
                if query.message is not None:
                    await query.message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)

    async def handle_inline_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        inline_query = update.inline_query
        if inline_query is None:
            return
        term = inline_query.query.strip()
        records, _ = (
            self.db.search(term, limit=20, offset=0)
            if term
            else self.db.list_recent(limit=20, offset=0)
        )
        results = []
        for rec in records:
            size_str = format_size(rec.total_size) if rec.total_size > 0 else "—"
            content = (
                f"📦 <b>{html.escape(rec.name)}</b>\n"
                f"💾 {size_str} · 📄 {rec.file_count} arquivo(s)\n"
                f"🔑 <code>{rec.info_hash}</code>\n\n"
                f"<code>{html.escape(rec.magnet_link)}</code>"
            )
            results.append(
                InlineQueryResultArticle(
                    id=str(rec.id),
                    title=rec.name,
                    description=f"{size_str} · {rec.file_count} arquivo(s)",
                    input_message_content=InputTextMessageContent(
                        message_text=content,
                        parse_mode=ParseMode.HTML,
                    ),
                )
            )
        await inline_query.answer(results, cache_time=10, is_personal=False)


async def _post_init(application: Application) -> None:
    commands = [
        BotCommand("buscar", "Buscar torrents no índice"),
        BotCommand("recentes", "Listar torrents recentes"),
        BotCommand("recomendar", "Recomendações baseadas no seu histórico"),
        BotCommand("historico", "Ver seus últimos downloads"),
        BotCommand("info", "Ver detalhes de um torrent pelo ID"),
        BotCommand("capa", "Definir imagem de capa de um torrent"),
        BotCommand("tag", "Adicionar tags a um torrent"),
        BotCommand("deletar", "Remover torrent do índice"),
        BotCommand("stats", "Ver estatísticas do índice"),
        BotCommand("help", "Mostrar ajuda"),
    ]
    await application.bot.set_my_commands(commands)


def build_application(settings: Settings) -> Application:
    """Construct and wire up the python-telegram-bot Application."""
    db = TorrentDatabase(settings.db_path)
    bot_app = BotApp(settings=settings, db=db)

    application = Application.builder().token(settings.bot_token).post_init(_post_init).build()

    application.add_handler(CommandHandler(["start", "help"], bot_app.cmd_start))
    application.add_handler(CommandHandler(["buscar", "search", "b"], bot_app.cmd_search))
    application.add_handler(CommandHandler(["recentes", "recent"], bot_app.cmd_recent))
    application.add_handler(CommandHandler(["recomendar", "recs", "para_voce"], bot_app.cmd_recommend))
    application.add_handler(CommandHandler(["historico", "history"], bot_app.cmd_history))
    application.add_handler(CommandHandler("info", bot_app.cmd_info))
    application.add_handler(CommandHandler(["capa", "cover"], bot_app.cmd_cover))
    application.add_handler(CommandHandler("tag", bot_app.cmd_tag))
    application.add_handler(CommandHandler(["deletar", "delete"], bot_app.cmd_delete))
    application.add_handler(CommandHandler("stats", bot_app.cmd_stats))
    application.add_handler(CommandHandler(["importar", "import"], bot_app.cmd_import))

    application.add_handler(
        MessageHandler(
            filters.PHOTO & filters.CaptionRegex(r"^/(?:capa|cover)\b"),
            bot_app.handle_photo_cover,
        )
    )
    application.add_handler(MessageHandler(filters.Document.ALL, bot_app.handle_torrent_document))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, bot_app.handle_text_message)
    )
    application.add_handler(CallbackQueryHandler(bot_app.handle_callback))
    application.add_handler(InlineQueryHandler(bot_app.handle_inline_query))

    return application
