import os
import csv
import io
import asyncio
from datetime import datetime
from decimal import Decimal, InvalidOperation
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from starlette.requests import Request
from pydantic import BaseModel, Field

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ==========================================
# KONFIGURASI ENVIRONMENT (RAILWAY)
# ==========================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "9011434124:AAEDYMdXVkYfj3c1093Iepo0p83DDWCizqY").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:CIfQFdaAEQUVvCcMafiCibdSvLVALFNm@postgres.railway.internal:5432/railway").strip()
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "https://jurnal-trading-production.up.railway.app").strip().rstrip("/")
ALLOWED_TELEGRAM_IDS = {
    x.strip() for x in os.getenv("ALLOWED_TELEGRAM_IDS", "6851320562").split(",") if x.strip()
}

QUICK_NOTES = [
    "Transfer Bank",
    "E-Wallet",
    "Koreksi Manual",
    "Profit / Bonus",
]

db_pool: asyncpg.Pool | None = None
tg_app: Application | None = None


def format_idr(amount: Decimal | float | int) -> str:
    val = int(round(float(amount or 0)))
    return f"Rp {val:,}".replace(",", ".")


# ==========================================
# DATABASE (POSTGRESQL)
# ==========================================
async def init_db():
    global db_pool
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL belum diatur di environment variables Railway.")
    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)
    async with db_pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id SERIAL PRIMARY KEY,
                tx_type VARCHAR(10) NOT NULL CHECK (tx_type IN ('ENTRY', 'DP', 'WD')),
                amount NUMERIC(16, 2) NOT NULL CHECK (amount > 0),
                note TEXT NOT NULL DEFAULT '',
                source VARCHAR(20) NOT NULL DEFAULT 'telegram',
                actor VARCHAR(100) NOT NULL DEFAULT 'system',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
        """)


async def insert_transaction(tx_type: str, amount: Decimal, note: str, source: str, actor: str) -> dict:
    clean_type = tx_type.strip().upper()
    if clean_type not in ("ENTRY", "DP", "WD"):
        raise ValueError("Jenis transaksi harus ENTRY, DP, atau WD.")
    if amount <= 0:
        raise ValueError("Nominal transaksi harus lebih dari 0.")

    clean_note = (note or "").strip()
    if clean_type in ("DP", "WD") and len(clean_note) < 3:
        raise ValueError(f"Catatan manual wajib diisi (minimal 3 karakter) untuk transaksi {clean_type}.")

    final_note = clean_note if clean_note else ("Entry tanpa catatan" if clean_type == "ENTRY" else "-")

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO transactions (tx_type, amount, note, source, actor)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id, tx_type, amount, note, source, actor, created_at
            """,
            clean_type,
            amount,
            final_note,
            source,
            actor,
        )
    return dict(row)


# ==========================================
# TELEGRAM BOT HANDLERS
# ==========================================
def is_authorized(user_id: int) -> bool:
    if not ALLOWED_TELEGRAM_IDS:
        return True
    return str(user_id) in ALLOWED_TELEGRAM_IDS


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("➕ DP", callback_data="FLOW_DP"),
            InlineKeyboardButton("➖ WD", callback_data="FLOW_WD"),
            InlineKeyboardButton("📈 Entry", callback_data="FLOW_ENTRY"),
        ],
        [
            InlineKeyboardButton("📊 Ringkasan & Riwayat", callback_data="SHOW_SUMMARY"),
            InlineKeyboardButton("❌ Batal", callback_data="CANCEL_FLOW"),
        ],
    ])


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return await update.message.reply_text("Maaf, ID Telegram kamu belum terdaftar.")
    context.user_data.clear()
    nama = update.effective_user.first_name or "User"
    teks = (
        f"Halo *{nama}* 👋\n\n"
        f"Pilih menu di bawah atau gunakan perintah cepat:\n"
        f"• `/dp 500000 Transfer BCA a.n Budi`\n"
        f"• `/wd 200000 Tarik saldo operasional`\n"
        f"• `/entry 100000 Setup posisi awal`"
    )
    await update.message.reply_text(teks, parse_mode="Markdown", reply_markup=main_menu_keyboard())


async def handle_quick_command(update: Update, context: ContextTypes.DEFAULT_TYPE, tx_type: str):
    if not is_authorized(update.effective_user.id):
        return await update.message.reply_text("Maaf, ID Telegram kamu belum terdaftar.")

    if not context.args:
        return await update.message.reply_text(
            f"Format salah. Contoh:\n`/{tx_type.lower()} 250000 Catatan transaksi di sini`",
            parse_mode="Markdown",
        )

    raw_amount = "".join(ch for ch in context.args[0] if ch.isdigit() or ch == ".")
    note = " ".join(context.args[1:]).strip()
    actor = f"@{update.effective_user.username}" if update.effective_user.username else str(update.effective_user.id)

    try:
        amount = Decimal(raw_amount)
        tx = await insert_transaction(tx_type, amount, note, "telegram", actor)
        await update.message.reply_text(
            f"✅ *Transaksi {tx['tx_type']} Tersimpan*\n"
            f"• Nominal: *{format_idr(tx['amount'])}*\n"
            f"• Catatan: _{tx['note']}_\n"
            f"• ID: `#{tx['id']}`",
            parse_mode="Markdown",
            reply_markup=main_menu_keyboard(),
        )
    except (InvalidOperation, ValueError) as exc:
        await update.message.reply_text(f"⚠️ {exc}", reply_markup=main_menu_keyboard())


async def cmd_dp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_quick_command(update, context, "DP")


async def cmd_wd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_quick_command(update, context, "WD")


async def cmd_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_quick_command(update, context, "ENTRY")


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if not is_authorized(query.from_user.id):
        return await query.message.reply_text("Maaf, ID Telegram kamu belum terdaftar.")

    data = query.data

    if data in ("FLOW_DP", "FLOW_WD", "FLOW_ENTRY"):
        tx_type = data.replace("FLOW_", "")
        context.user_data["step"] = "AMOUNT"
        context.user_data["tx_type"] = tx_type
        return await query.message.reply_text(
            f"Masukkan *nominal* untuk *{tx_type}* (contoh: `500000`):",
            parse_mode="Markdown",
        )

    if data == "CANCEL_FLOW":
        context.user_data.clear()
        return await query.message.reply_text("Alur transaksi dibatalkan.", reply_markup=main_menu_keyboard())

    if data == "SHOW_SUMMARY":
        async with db_pool.acquire() as conn:
            summary = await conn.fetchrow("""
                SELECT
                    COALESCE(SUM(CASE WHEN tx_type = 'DP' THEN amount ELSE 0 END), 0) AS total_dp,
                    COALESCE(SUM(CASE WHEN tx_type = 'WD' THEN amount ELSE 0 END), 0) AS total_wd,
                    COALESCE(SUM(CASE WHEN tx_type = 'ENTRY' THEN amount ELSE 0 END), 0) AS total_entry
                FROM transactions
            """)
            rows = await conn.fetch(
                "SELECT tx_type, amount, note FROM transactions ORDER BY created_at DESC, id DESC LIMIT 5"
            )

        recent_lines = (
            "\n".join(f"• *[{r['tx_type']}]* {format_idr(r['amount'])} — _{r['note']}_" for r in rows)
            if rows
            else "_Belum ada transaksi._"
        )
        return await query.message.reply_text(
            f"📊 *Ringkasan Transaksi*\n"
            f"• Total DP: *{format_idr(summary['total_dp'])}*\n"
            f"• Total WD: *{format_idr(summary['total_wd'])}*\n"
            f"• Total Entry: *{format_idr(summary['total_entry'])}*\n\n"
            f"🕒 *5 Transaksi Terakhir:*\n{recent_lines}",
            parse_mode="Markdown",
            reply_markup=main_menu_keyboard(),
        )

    if data.startswith("NOTE_"):
        if context.user_data.get("step") != "NOTE":
            return
        chosen_note = data.replace("NOTE_", "", 1)
        context.user_data["note"] = chosen_note
        context.user_data["step"] = "CONFIRM"
        tx_type = context.user_data["tx_type"]
        amount = context.user_data["amount"]
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Simpan", callback_data="SAVE_TX"),
                InlineKeyboardButton("✏️ Ubah Catatan", callback_data="EDIT_NOTE"),
            ],
            [InlineKeyboardButton("❌ Batal", callback_data="CANCEL_FLOW")],
        ])
        return await query.message.reply_text(
            f"Konfirmasi transaksi:\n"
            f"• Jenis: *{tx_type}*\n"
            f"• Nominal: *{format_idr(amount)}*\n"
            f"• Catatan: *{chosen_note}*",
            parse_mode="Markdown",
            reply_markup=kb,
        )

    if data == "EDIT_NOTE":
        if "tx_type" not in context.user_data:
            return
        context.user_data["step"] = "NOTE"
        return await query.message.reply_text("Silakan ketik *catatan manual* baru:", parse_mode="Markdown")

    if data == "SAVE_TX":
        if context.user_data.get("step") != "CONFIRM":
            return
        tx_type = context.user_data["tx_type"]
        amount = Decimal(str(context.user_data["amount"]))
        note = context.user_data["note"]
        actor = f"@{query.from_user.username}" if query.from_user.username else str(query.from_user.id)

        try:
            tx = await insert_transaction(tx_type, amount, note, "telegram", actor)
            context.user_data.clear()
            return await query.message.reply_text(
                f"🎉 *Transaksi #{tx['id']} Berhasil Disimpan!*\n"
                f"• Jenis: *{tx['tx_type']}*\n"
                f"• Nominal: *{format_idr(tx['amount'])}*\n"
                f"• Catatan: _{tx['note']}_",
                parse_mode="Markdown",
                reply_markup=main_menu_keyboard(),
            )
        except ValueError as exc:
            return await query.message.reply_text(f"⚠️ {exc}", reply_markup=main_menu_keyboard())


async def on_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    step = context.user_data.get("step")
    if not step:
        return

    text = update.message.text.strip()
    tx_type = context.user_data.get("tx_type", "DP")

    if step == "AMOUNT":
        raw_amount = "".join(ch for ch in text if ch.isdigit() or ch == ".")
        try:
            amount = Decimal(raw_amount)
            if amount <= 0:
                raise ValueError
        except (InvalidOperation, ValueError):
            return await update.message.reply_text(
                "Nominal tidak valid. Masukkan angka lebih dari 0 (contoh: `250000`):",
                parse_mode="Markdown",
            )

        context.user_data["amount"] = str(amount)
        context.user_data["step"] = "NOTE"

        rows = [
            [
                InlineKeyboardButton(QUICK_NOTES[0], callback_data=f"NOTE_{QUICK_NOTES[0]}"),
                InlineKeyboardButton(QUICK_NOTES[1], callback_data=f"NOTE_{QUICK_NOTES[1]}"),
            ],
            [
                InlineKeyboardButton(QUICK_NOTES[2], callback_data=f"NOTE_{QUICK_NOTES[2]}"),
                InlineKeyboardButton(QUICK_NOTES[3], callback_data=f"NOTE_{QUICK_NOTES[3]}"),
            ],
        ]
        if tx_type == "ENTRY":
            rows.append([InlineKeyboardButton("⏭️ Lewati Catatan", callback_data="NOTE_Entry tanpa catatan")])

        status_label = "(opsional)" if tx_type == "ENTRY" else "(*wajib diisi*)"
        return await update.message.reply_text(
            f"Ketik *catatan manual* untuk *{tx_type}* sebesar *{format_idr(amount)}* {status_label}, atau pilih *Quick Note*:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(rows),
        )

    if step == "NOTE":
        if tx_type in ("DP", "WD") and len(text) < 3:
            return await update.message.reply_text(
                f"⚠️ Catatan manual untuk *{tx_type}* wajib diisi minimal 3 karakter.",
                parse_mode="Markdown",
            )

        context.user_data["note"] = text
        context.user_data["step"] = "CONFIRM"
        amount = context.user_data["amount"]
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Simpan", callback_data="SAVE_TX"),
                InlineKeyboardButton("✏️ Ubah Catatan", callback_data="EDIT_NOTE"),
            ],
            [InlineKeyboardButton("❌ Batal", callback_data="CANCEL_FLOW")],
        ])
        return await update.message.reply_text(
            f"Konfirmasi transaksi:\n"
            f"• Jenis: *{tx_type}*\n"
            f"• Nominal: *{format_idr(amount)}*\n"
            f"• Catatan: *{text}*",
            parse_mode="Markdown",
            reply_markup=kb,
        )


def build_telegram_app() -> Application | None:
    if not BOT_TOKEN:
        return None
    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("dp", cmd_dp))
    application.add_handler(CommandHandler("wd", cmd_wd))
    application.add_handler(CommandHandler("entry", cmd_entry))
    application.add_handler(CallbackQueryHandler(on_callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text_message))
    return application


# ==========================================
# FASTAPI LIFESPAN & ROUTES
# ==========================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    global tg_app
    await init_db()
    tg_app = build_telegram_app()

    polling_task = None
    if tg_app:
        await tg_app.initialize()
        await tg_app.start()
        if WEBHOOK_URL:
            await tg_app.bot.set_webhook(url=f"{WEBHOOK_URL}/telegram-webhook")
        else:
            polling_task = asyncio.create_task(tg_app.updater.start_polling())

    yield

    if tg_app:
        if polling_task:
            await tg_app.updater.stop()
        await tg_app.stop()
        await tg_app.shutdown()
    if db_pool:
        await db_pool.close()


app = FastAPI(title="Transaksi Bot & Dashboard", lifespan=lifespan)
templates = Jinja2Templates(directory="templates")


class TransactionCreate(BaseModel):
    tx_type: str
    amount: Decimal = Field(gt=0)
    note: str = ""
    actor: str = "Web Admin"


@app.get("/", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.post("/telegram-webhook")
async def telegram_webhook(request: Request):
    if not tg_app:
        raise HTTPException(status_code=503, detail="Bot belum dikonfigurasi")
    payload = await request.json()
    update = Update.de_json(payload, tg_app.bot)
    await tg_app.process_update(update)
    return {"ok": True}


@app.get("/api/transactions")
async def get_transactions(
    tx_type: str = Query("ALL", alias="type"),
    search: str = Query(""),
    limit: int = Query(100, ge=1, le=500),
):
    conditions = []
    params = []

    if tx_type and tx_type.upper() != "ALL":
        params.append(tx_type.upper())
        conditions.append(f"tx_type = ${len(params)}")

    if search.strip():
        params.append(f"%{search.strip()}%")
        conditions.append(f"(note ILIKE ${len(params)} OR actor ILIKE ${len(params)} OR tx_type ILIKE ${len(params)})")

    params.append(limit)
    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            f"SELECT id, tx_type, amount, note, source, actor, created_at FROM transactions {where_sql} ORDER BY created_at DESC, id DESC LIMIT ${len(params)}",
            *params,
        )
        summary = await conn.fetchrow("""
            SELECT
                COALESCE(SUM(CASE WHEN tx_type = 'DP' THEN amount ELSE 0 END), 0) AS total_dp,
                COALESCE(SUM(CASE WHEN tx_type = 'WD' THEN amount ELSE 0 END), 0) AS total_wd,
                COALESCE(SUM(CASE WHEN tx_type = 'ENTRY' THEN amount ELSE 0 END), 0) AS total_entry
            FROM transactions
        """)

    return {
        "summary": {
            "total_dp": float(summary["total_dp"]),
            "total_wd": float(summary["total_wd"]),
            "total_entry": float(summary["total_entry"]),
        },
        "transactions": [
            {
                "id": r["id"],
                "tx_type": r["tx_type"],
                "amount": float(r["amount"]),
                "note": r["note"],
                "source": r["source"],
                "actor": r["actor"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ],
    }


@app.post("/api/transactions")
async def create_transaction_api(payload: TransactionCreate):
    try:
        tx = await insert_transaction(
            tx_type=payload.tx_type,
            amount=payload.amount,
            note=payload.note,
            source="web",
            actor=payload.actor,
        )
        return {
            "id": tx["id"],
            "tx_type": tx["tx_type"],
            "amount": float(tx["amount"]),
            "note": tx["note"],
            "source": tx["source"],
            "actor": tx["actor"],
            "created_at": tx["created_at"].isoformat(),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/transactions/export")
async def export_transactions_csv():
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, tx_type, amount, note, source, actor, created_at FROM transactions ORDER BY created_at DESC, id DESC"
        )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "Jenis", "Nominal", "Catatan Manual", "Sumber", "Actor", "Waktu"])
    for r in rows:
        writer.writerow([r["id"], r["tx_type"], r["amount"], r["note"], r["source"], r["actor"], r["created_at"].isoformat()])

    buf.seek(0)
    filename = f"transaksi-{datetime.now().strftime('%Y-%m-%d')}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
