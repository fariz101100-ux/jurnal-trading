import os
import sqlite3
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from flask import Flask, render_template, jsonify, request, abort
import telebot
from telebot import types

# ==============================================================================
# 1. KONFIGURASI UTAMA (GUNAKAN ENVIRONMENT VARIABLES RAILWAY UNTUK KEAMANAN)
# ==============================================================================
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "9011434124:AAEDYMdXVkYfj3c1093Iepo0p83DDWCizqY")
TELEGRAM_CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "6851320562")
NAMA_BRAND         = "JURNAL TRADING MAS AJI ( JTMA )"
GAYA_TRADING       = "SCALPING"
TARGET_SALDO_AWAL  = 1000.00  # Target saldo awal ($1,000.00)
PORT_WEB           = int(os.environ.get("PORT", 8080))
RAILWAY_DOMAIN     = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")
DEFAULT_WEB_URL    = "https://jurnal-trading-production.up.railway.app/"
# ==============================================================================

# Menggunakan zona waktu resmi Jakarta (WIB)
WIB = ZoneInfo("Asia/Jakarta")

# Menyimpan database di folder /data jika Volume Railway terpasang
if os.path.isdir("/data"):
    DB_NAME = "/data/trading_journal_usd.db"
else:
    DB_NAME = "trading_journal_usd.db"

app = Flask(__name__)
bot = telebot.TeleBot(TELEGRAM_BOT_TOKEN, threaded=False)
user_states = {}

# Daftar instrumen dikelompokkan sesuai kategori aslinya
PAIR_BY_KATEGORI = {
    "Forex": ["EURUSD", "USDJPY", "USDCHF", "GBPUSD", "AUDUSD", "USDCAD", "NZDUSD", "EURJPY", "GBPJPY"],
    "Komoditas": ["XAUUSD", "XAGUSD", "USOIL", "UKOIL", "XPTUSD", "NATGAS"],
    "Crypto": ["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "BNBUSD", "ADAUSD"],
    "Index": ["US100", "US30", "US500", "DE40", "UK100", "JP225"],
    "Saham": ["AAPL", "TSLA", "NVDA", "MSFT", "AMZN", "META", "GOOGL"]
}

NAMA_BULAN_ID = {
    "01": "Januari", "02": "Februari", "03": "Maret", "04": "April",
    "05": "Mei", "06": "Juni", "07": "Juli", "08": "Agustus",
    "09": "September", "10": "Oktober", "11": "November", "12": "Desember"
}


def format_nama_bulan(ym_str):
    # ym_str format: "YYYY-MM"
    try:
        tahun, bln = ym_str.split("-")
        return f"{NAMA_BULAN_ID.get(bln, bln)} {tahun}"
    except Exception:
        return ym_str


# ==============================================================================
# 2. DATABASE SQLITE (OTOMATIS DIBUAT SAAT PERTAMA JALAN)
# ==============================================================================
def init_db():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kategori TEXT,
            broker TEXT,
            pair TEXT,
            arah TEXT,
            lot REAL,
            entry_price TEXT,
            status TEXT,
            hasil TEXT,
            pnl REAL DEFAULT 0,
            rr REAL DEFAULT 0,
            waktu_open TEXT,
            waktu_close TEXT,
            sesi TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS kas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tipe TEXT,
            nominal REAL,
            waktu TEXT,
            catatan TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('target_saldo', ?)", (str(TARGET_SALDO_AWAL),))
    trade_cols = [row[1] for row in c.execute("PRAGMA table_info(trades)").fetchall()]
    if "catatan" not in trade_cols:
        c.execute("ALTER TABLE trades ADD COLUMN catatan TEXT DEFAULT ''")
    kas_cols = [row[1] for row in c.execute("PRAGMA table_info(kas)").fetchall()]
    if "catatan" not in kas_cols:
        c.execute("ALTER TABLE kas ADD COLUMN catatan TEXT DEFAULT ''")
    conn.commit()
    conn.close()


def get_db():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn


def deteksi_sesi(dt_wib):
    jam = dt_wib.hour
    if 6 <= jam < 14:
        return "Asia"
    elif 14 <= jam < 19:
        return "London"
    else:
        return "NY"


def format_usd(angka):
    tanda = "-" if angka < 0 else ""
    nilai = abs(float(angka))
    return f"{tanda}${nilai:,.2f}"


# ==============================================================================
# 3. MENU & LOGIKA BOT TELEGRAM
# ==============================================================================
def main_menu():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(
        types.KeyboardButton("🟢 Trade Long (Buy)"),
        types.KeyboardButton("🔴 Trade Short (Sell)"),
        types.KeyboardButton("✅ Update Hasil Trade"),
        types.KeyboardButton("💳 Deposit / Withdraw"),
        types.KeyboardButton("📊 Laporan Harian & Web"),
        types.KeyboardButton("📅 Rekap Bulanan & Tahunan"),
        types.KeyboardButton("🌐 Buka Link Web"),
        types.KeyboardButton("🗑️ Hapus Riwayat (3 Terakhir)"),
        types.KeyboardButton("🎯 Ubah Target Saldo"),
        types.KeyboardButton("📥 Ekspor CSV")
    )
    return markup


def nav_keyboard(buttons_list, row_width=3, include_back=True):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=row_width)
    if buttons_list:
        markup.add(*buttons_list)
    nav_row = []
    if include_back:
        nav_row.append(types.KeyboardButton("⬅️ Kembali"))
    nav_row.append(types.KeyboardButton("❌ Batal"))
    markup.row(*nav_row)
    return markup


def is_authorized(message):
    return str(message.chat.id) == str(TELEGRAM_CHAT_ID)


def prompt_step(chat_id, state):
    step = state.get("step")

    if step == "pilih_kategori":
        markup = nav_keyboard(["Forex", "Komoditas", "Crypto", "Index", "Saham"], row_width=3, include_back=True)
        bot.send_message(
            chat_id,
            f"📌 Arah: *{state['arah']}*\nPilih kategori instrumen:",
            parse_mode="Markdown",
            reply_markup=markup
        )

    elif step == "pilih_broker":
        markup = nav_keyboard(["MT5 Finex", "MT5 Exness", "MT5 HFM", "Broker Lain"], row_width=2, include_back=True)
        bot.send_message(
            chat_id,
            f"📂 Kategori: *{state['kategori']}*\n🏦 Pilih Akun / Broker:",
            parse_mode="Markdown",
            reply_markup=markup
        )

    elif step == "input_pair":
        kategori = state.get("kategori", "Forex")
        daftar_pair = PAIR_BY_KATEGORI.get(kategori, PAIR_BY_KATEGORI["Forex"])
        markup = nav_keyboard(daftar_pair, row_width=3, include_back=True)
        contoh = daftar_pair[0] if daftar_pair else "EURUSD"
        bot.send_message(
            chat_id,
            f"💱 Pilih atau ketik *Pair / Simbol {kategori}* (misal: `{contoh}`):",
            parse_mode="Markdown",
            reply_markup=markup
        )

    elif step == "input_lot":
        markup = nav_keyboard(["0.01", "0.02", "0.03", "0.05", "0.10", "0.20", "0.50", "1.00"], row_width=4, include_back=True)
        bot.send_message(
            chat_id,
            f"📏 Pair: *{state['pair']}*\nPilih atau ketik ukuran **Lot**:",
            parse_mode="Markdown",
            reply_markup=markup
        )

    elif step == "input_entry":
        markup = nav_keyboard([], include_back=True)
        bot.send_message(
            chat_id,
            f"🎯 Lot: *{state['lot']}*\nKetik **Harga Entry** (contoh: `1.08540` atau `3635.49`):",
            parse_mode="Markdown",
            reply_markup=markup
        )

    elif step == "pilih_kas":
        markup = nav_keyboard(["📥 Deposit", "📤 Withdraw"], row_width=2, include_back=True)
        bot.send_message(chat_id, "Pilih jenis transaksi dana ($):", reply_markup=markup)

    elif step == "input_catatan_trade":
        markup = nav_keyboard(["Setup Valid", "Scalping Cepat", "News / Volatil", "Lewati"], row_width=2, include_back=True)
        bot.send_message(
            chat_id,
            f"📝 Entry: `{state['entry_price']}`\nPilih atau ketik **Catatan / Setup Trade** (atau klik *Lewati*):",
            parse_mode="Markdown",
            reply_markup=markup
        )

    elif step == "input_nominal_kas":
        markup = nav_keyboard([], include_back=True)
        bot.send_message(
            chat_id,
            f"Masukkan nominal **{state['tipe_kas']}** dalam Dolar ($) (contoh: `100` atau `250.50`):",
            parse_mode="Markdown",
            reply_markup=markup
        )

    elif step == "input_catatan_kas":
        markup = nav_keyboard(["Modal Awal", "Tambah Margin", "Ambil Profit", "Lewati"], row_width=2, include_back=True)
        bot.send_message(
            chat_id,
            f"📝 Nominal {state['tipe_kas']}: *{format_usd(state['nominal_kas'])}*\nPilih atau ketik **Catatan Kas** (atau klik *Lewati*):",
            parse_mode="Markdown",
            reply_markup=markup
        )

    elif step == "input_target":
        markup = nav_keyboard([], include_back=True)
        bot.send_message(
            chat_id,
            "🎯 Masukkan nominal **Target Saldo** baru dalam Dolar (contoh: `1000` atau `2500.50`):",
            parse_mode="Markdown",
            reply_markup=markup
        )


@bot.message_handler(commands=['start', 'menu'])
def cmd_start(message):
    if not is_authorized(message):
        bot.reply_to(message, f"⛔ Akses ditolak. ID Anda: `{message.chat.id}`", parse_mode="Markdown")
        return
    user_states.pop(message.chat.id, None)
    now_str = datetime.now(WIB).strftime("%d-%m-%Y %H:%M WIB")
    pesan = (
        f"👋 Selamat datang di *{NAMA_BRAND}*!\n"
        f"🕒 Waktu Jakarta: `{now_str}`\n"
        f"⚡ Mode: `Webhook (Hemat Kuota)`\n"
        f"ID Akun Anda: `{message.chat.id}`\n\n"
        "Silakan pilih menu di bawah untuk mencatat transaksi atau melihat laporan:"
    )
    bot.send_message(message.chat.id, pesan, parse_mode="Markdown", reply_markup=main_menu())


@bot.message_handler(func=lambda m: m.text in ["🟢 Trade Long (Buy)", "🔴 Trade Short (Sell)"])
def start_trade(message):
    if not is_authorized(message):
        return
    arah = "Long" if "Long" in message.text else "Short"
    state = {"step": "pilih_kategori", "arah": arah}
    user_states[message.chat.id] = state
    prompt_step(message.chat.id, state)


@bot.message_handler(func=lambda m: m.text == "✅ Update Hasil Trade")
def list_open_trades(message):
    if not is_authorized(message):
        return
    conn = get_db()
    opens = conn.execute("SELECT * FROM trades WHERE status = 'OPEN' ORDER BY id DESC").fetchall()
    conn.close()

    if not opens:
        bot.send_message(
            message.chat.id,
            "ℹ️ Tidak ada posisi *OPEN* saat ini. Silakan catat trade baru terlebih dahulu.",
            parse_mode="Markdown",
            reply_markup=main_menu()
        )
        return

    markup = types.InlineKeyboardMarkup(row_width=1)
    for t in opens:
        label = f"#{t['id']} | {t['pair']} ({t['arah']} {t['lot']} lot) @ {t['entry_price']} [{t['broker']}]"
        markup.add(types.InlineKeyboardButton(label, callback_data=f"close_{t['id']}"))
    bot.send_message(message.chat.id, "📋 Pilih posisi yang ingin di-update hasilnya:", reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data.startswith("close_"))
def callback_select_trade(call):
    if str(call.message.chat.id) != str(TELEGRAM_CHAT_ID):
        return
    trade_id = int(call.data.split("_")[1])
    conn = get_db()
    trade = conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
    conn.close()

    if not trade:
        bot.answer_callback_query(call.id, "Data trade tidak ditemukan.")
        return

    user_states[call.message.chat.id] = {
        "step": "input_pnl",
        "trade_id": trade_id,
        "broker": trade["broker"],
        "lot": trade["lot"],
        "pair": trade["pair"]
    }
    bot.answer_callback_query(call.id)

    info_komisi = ""
    if trade["broker"] == "MT5 Finex":
        estimasi_komisi = round(float(trade["lot"]) * 1.0, 2)
        info_komisi = (
            f"\nℹ️ *Info Akun MT5 Finex ({trade['lot']} lot):*\n"
            f"• Jika ketik angka biasa (misal `2.30`), sistem mencatat sesuai input.\n"
            f"• Jika ingin otomatis dipotong komisi Finex (`-${estimasi_komisi:.2f}` untuk {trade['lot']} lot), "
            f"tambahkan huruf `k` di belakang angka (contoh: `2.32k` → otomatis tercatat `+{2.32 - estimasi_komisi:.2f}`).\n"
        )

    pesan = (
        f"💰 Masukkan hasil **Profit / Loss (dalam Dolar $)** untuk Trade #{trade_id} (*{trade['pair']}*):\n\n"
        "• Profit bersih ketik angka positif, contoh: `2.30` atau `25.50`\n"
        "• Loss ketik tanda minus, contoh: `-0.80` atau `-12.00`\n"
        "• Impas (BE) ketik: `0`\n"
        f"{info_komisi}"
    )
    bot.send_message(
        call.message.chat.id,
        pesan,
        parse_mode="Markdown",
        reply_markup=nav_keyboard([], include_back=True)
    )


@bot.message_handler(func=lambda m: m.text == "🗑️ Hapus Riwayat (3 Terakhir)")
def list_recent_trades_to_delete(message):
    if not is_authorized(message):
        return
    conn = get_db()
    recents = conn.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 3").fetchall()
    conn.close()

    if not recents:
        bot.send_message(message.chat.id, "ℹ️ Belum ada riwayat transaksi yang tersimpan.", reply_markup=main_menu())
        return

    markup = types.InlineKeyboardMarkup(row_width=1)
    for t in recents:
        if t["status"] == "OPEN":
            status_txt = "OPEN"
        else:
            status_txt = f"{t['hasil']} ({format_usd(t['pnl'])})"
        label = f"🗑️ #{t['id']} | {t['pair']} {t['arah']} {t['lot']} lot | {status_txt}"
        markup.add(types.InlineKeyboardButton(label, callback_data=f"del_{t['id']}"))
    markup.add(types.InlineKeyboardButton("❌ Batal Hapus", callback_data="del_cancel"))

    bot.send_message(
        message.chat.id,
        "🗑️ *Pilih 1 dari 3 transaksi terakhir yang salah input untuk dihapus:*",
        parse_mode="Markdown",
        reply_markup=markup
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("del_"))
def callback_delete_trade(call):
    if str(call.message.chat.id) != str(TELEGRAM_CHAT_ID):
        return
    bot.answer_callback_query(call.id)

    if call.data == "del_cancel":
        bot.edit_message_text("❌ Penghapusan riwayat dibatalkan.", call.message.chat.id, call.message.message_id)
        return

    trade_id = int(call.data.split("_")[1])
    conn = get_db()
    trade = conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
    if not trade:
        conn.close()
        bot.edit_message_text("⚠️ Transaksi sudah terhapus atau tidak ditemukan.", call.message.chat.id, call.message.message_id)
        return

    conn.execute("DELETE FROM trades WHERE id = ?", (trade_id,))
    conn.commit()
    conn.close()

    stats = hitung_statistik()
    bot.edit_message_text(
        f"✅ Transaksi *#{trade_id} ({trade['pair']} {trade['arah']} {trade['lot']} lot)* berhasil dihapus!\n"
        f"💵 Saldo Terbaru: *{format_usd(stats['saldo'])}*",
        call.message.chat.id,
        call.message.message_id,
        parse_mode="Markdown"
    )


@bot.message_handler(func=lambda m: m.text == "📅 Rekap Bulanan & Tahunan")
def send_monthly_and_yearly_report(message):
    if not is_authorized(message):
        return
    stats = hitung_statistik()
    web_url = f"https://{RAILWAY_DOMAIN}/" if RAILWAY_DOMAIN else DEFAULT_WEB_URL

    baris_bulan = []
    for m_item in stats["monthly_trades_list"]:
        tanda_bln = " (Bulan Ini)" if m_item["is_current"] else ""
        baris_bulan.append(
            f"• *{m_item['label']}{tanda_bln}:* `{format_usd(m_item['total_pnl'])}` ({m_item['total_count']} trade, {m_item['win_count']}W)"
        )

    baris_tahun = []
    for y_item in stats["yearly_summary_list"]:
        baris_tahun.append(
            f"• *Tahun {y_item['tahun']}:* `{format_usd(y_item['total_pnl'])}` ({y_item['total_count']} trade, WR {y_item['win_rate']}%)"
        )

    teks = (
        f"📅 *REKAP BULANAN & TAHUNAN — {NAMA_BRAND}*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 *Riwayat Per Bulan (Data Aman Tersimpan):*\n"
        + ("\n".join(baris_bulan) if baris_bulan else "• Belum ada data bulanan.")
        + "\n\n"
        f"📆 *Ringkasan Tahunan:*\n"
        + ("\n".join(baris_tahun) if baris_tahun else "• Belum ada data tahunan.")
        + "\n━━━━━━━━━━━━━━━━━━━━\n"
        f"🌐 *Dashboard Web:* {web_url}"
    )
    bot.send_message(message.chat.id, teks, parse_mode="Markdown", reply_markup=main_menu())


@bot.message_handler(func=lambda m: m.text == "🌐 Buka Link Web")
def send_web_link(message):
    if not is_authorized(message):
        return
    web_url = f"https://{RAILWAY_DOMAIN}/" if RAILWAY_DOMAIN else DEFAULT_WEB_URL
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("🚀 Buka Dashboard Jurnal Trading", url=web_url))
    pesan = (
        f"🌐 *DASHBOARD WEB {NAMA_BRAND}*\n"
        f"Klik tombol di bawah atau tautan berikut untuk membuka jurnal Anda:\n"
        f"{web_url}"
    )
    bot.send_message(message.chat.id, pesan, parse_mode="Markdown", reply_markup=markup)


@bot.message_handler(func=lambda m: m.text == "💳 Deposit / Withdraw")
def start_kas(message):
    if not is_authorized(message):
        return
    state = {"step": "pilih_kas"}
    user_states[message.chat.id] = state
    prompt_step(message.chat.id, state)


@bot.message_handler(func=lambda m: m.text == "📥 Ekspor CSV")
def send_csv_export(message):
    if not is_authorized(message):
        return
    web_url = f"https://{RAILWAY_DOMAIN}" if RAILWAY_DOMAIN else DEFAULT_WEB_URL.rstrip("/")
    pesan = (
        f"📥 *EKSPOR BACKUP DATA CSV — {NAMA_BRAND}*\n"
        f"Unduh riwayat data Anda melalui tautan berikut:\n"
        f"• Riwayat Trade: `{web_url}/export/trades.csv`\n"
        f"• Mutasi Kas & Saldo: `{web_url}/export/mutasi.csv`"
    )
    bot.send_message(message.chat.id, pesan, parse_mode="Markdown", reply_markup=main_menu())


@bot.message_handler(func=lambda m: m.text == "🎯 Ubah Target Saldo")
def start_target(message):
    if not is_authorized(message):
        return
    state = {"step": "input_target"}
    user_states[message.chat.id] = state
    prompt_step(message.chat.id, state)


@bot.message_handler(func=lambda m: m.text == "📊 Laporan Harian & Web")
def send_summary(message):
    if not is_authorized(message):
        return
    stats = hitung_statistik()
    web_url = f"https://{RAILWAY_DOMAIN}/" if RAILWAY_DOMAIN else DEFAULT_WEB_URL
    teks = (
        f"📊 *RINGKASAN {NAMA_BRAND}*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💵 *Saldo Saat Ini:* {format_usd(stats['saldo'])}\n"
        f"🎯 *Target Saldo:* {format_usd(stats['target'])} ({stats['progres_target']}%)\n"
        f"📈 *Profit Bersih:* {format_usd(stats['net_pnl'])}\n"
        f"🏆 *Win Rate:* {stats['win_rate']}% ({stats['win_count']}W / {stats['loss_count']}L / {stats['be_count']}BE)\n"
        f"⚖️ *Profit Factor:* {stats['profit_factor']}\n"
        f"🔥 *Streak Disiplin:* {stats['win_streak']}x Menang Beruntun\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🌐 *Web:* {web_url}"
    )
    bot.send_message(message.chat.id, teks, parse_mode="Markdown", reply_markup=main_menu())


@bot.message_handler(func=lambda m: True)
def handle_steps(message):
    if not is_authorized(message):
        return
    chat_id = message.chat.id
    text = message.text.strip()

    if text == "❌ Batal":
        user_states.pop(chat_id, None)
        bot.send_message(chat_id, "❌ Proses dibatalkan. Kembali ke menu utama.", reply_markup=main_menu())
        return

    state = user_states.get(chat_id)
    if not state:
        bot.send_message(chat_id, "Silakan pilih menu di bawah:", reply_markup=main_menu())
        return

    step = state.get("step")

    # Logika tombol Kembali untuk mundur 1 langkah
    if text == "⬅️ Kembali":
        prev_map = {
            "pilih_kategori": None,
            "pilih_broker": "pilih_kategori",
            "input_pair": "pilih_broker",
            "input_lot": "input_pair",
            "input_entry": "input_lot",
            "input_catatan_trade": "input_entry",
            "input_pnl": None,
            "pilih_kas": None,
            "input_nominal_kas": "pilih_kas",
            "input_catatan_kas": "input_nominal_kas",
            "input_target": None
        }
        prev_step = prev_map.get(step)
        if not prev_step:
            user_states.pop(chat_id, None)
            bot.send_message(chat_id, "↩️ Kembali ke menu utama.", reply_markup=main_menu())
        else:
            state["step"] = prev_step
            prompt_step(chat_id, state)
        return

    if step == "pilih_kategori":
        valid_kategori = list(PAIR_BY_KATEGORI.keys())
        if text not in valid_kategori:
            bot.send_message(chat_id, "⚠️ Silakan pilih kategori yang tersedia di tombol.")
            return
        state["kategori"] = text
        state["step"] = "pilih_broker"
        prompt_step(chat_id, state)

    elif step == "pilih_broker":
        state["broker"] = text
        state["step"] = "input_pair"
        prompt_step(chat_id, state)

    elif step == "input_pair":
        state["pair"] = text.upper()
        state["step"] = "input_lot"
        prompt_step(chat_id, state)

    elif step == "input_lot":
        try:
            lot_val = float(text.replace(",", "."))
            if lot_val <= 0:
                raise ValueError
            state["lot"] = lot_val
            state["step"] = "input_entry"
            prompt_step(chat_id, state)
        except ValueError:
            bot.send_message(chat_id, "⚠️ Format lot salah. Masukkan angka lebih dari 0 seperti `0.01`:")

    elif step == "input_entry":
        state["entry_price"] = text
        state["step"] = "input_catatan_trade"
        prompt_step(chat_id, state)

    elif step == "input_catatan_trade":
        catatan_trade = "" if text.lower() == "lewati" else text
        now_wib = datetime.now(WIB)
        sesi = deteksi_sesi(now_wib)
        waktu_str = now_wib.strftime("%Y-%m-%d %H:%M:%S")
        conn = get_db()
        conn.execute("""
            INSERT INTO trades (kategori, broker, pair, arah, lot, entry_price, status, waktu_open, sesi, catatan)
            VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?)
        """, (state["kategori"], state["broker"], state["pair"], state["arah"], state["lot"], state["entry_price"], waktu_str, sesi, catatan_trade))
        conn.commit()
        conn.close()

        user_states.pop(chat_id, None)
        cat_line = f"\n• Catatan: _{catatan_trade}_" if catatan_trade else ""
        pesan = (
            f"✅ *POSISI TERCATAT (OPEN)*\n"
            f"• Instrumen: *{state['pair']}* ({state['kategori']})\n"
            f"• Akun: {state['broker']}\n"
            f"• Arah: *{state['arah']}* | Lot: *{state['lot']}*\n"
            f"• Entry: `{state['entry_price']}` | Sesi: *{sesi}*{cat_line}\n"
            f"• Waktu: `{waktu_str} WIB`\n\n"
            "Klik *✅ Update Hasil Trade* jika posisi sudah ditutup."
        )
        bot.send_message(chat_id, pesan, parse_mode="Markdown", reply_markup=main_menu())

    elif step == "input_pnl":
        try:
            raw_text = text.lower().replace("$", "").replace(",", ".").strip()
            potong_komisi = False
            if raw_text.endswith("k"):
                potong_komisi = True
                raw_text = raw_text[:-1].strip()

            pnl = float(raw_text)
            komisi_val = 0.0
            catatan_komisi = ""

            if potong_komisi:
                lot_trade = float(state.get("lot", 0))
                komisi_val = round(lot_trade * 1.0, 2)  # $1.00 per 1.00 lot ($0.01 per 0.01 lot)
                pnl = round(pnl - komisi_val, 2)
                catatan_komisi = f"\n• Potongan Komisi Finex: `-{format_usd(komisi_val)}`"

            hasil = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "BE")
            now_wib = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")

            conn = get_db()
            conn.execute("""
                UPDATE trades SET status='CLOSED', hasil=?, pnl=?, waktu_close=? WHERE id=?
            """, (hasil, pnl, now_wib, state["trade_id"]))
            conn.commit()
            conn.close()

            user_states.pop(chat_id, None)
            stats = hitung_statistik()
            ikon = "🟢 PROFIT" if pnl > 0 else ("🔴 LOSS" if pnl < 0 else "⚪ IMPAS (BE)")
            pesan = (
                f"🏁 *TRADE #{state['trade_id']} SELESAI*\n"
                f"• Hasil Bersih: *{ikon}* ({format_usd(pnl)}){catatan_komisi}\n"
                f"• Saldo Terbaru: *{format_usd(stats['saldo'])}*\n"
                f"• Progres Target: *{stats['progres_target']}%*\n\n"
                "Grafik Web Dashboard telah diperbarui otomatis!"
            )
            bot.send_message(chat_id, pesan, parse_mode="Markdown", reply_markup=main_menu())
        except ValueError:
            bot.send_message(chat_id, "⚠️ Masukkan angka Dolar yang valid (contoh: `2.30`, `2.32k`, atau `-0.80`):")

    elif step == "pilih_kas":
        if text not in ["📥 Deposit", "📤 Withdraw"]:
            bot.send_message(chat_id, "Pilih tombol Deposit atau Withdraw.")
            return
        state["tipe_kas"] = "DEPOSIT" if "Deposit" in text else "WITHDRAW"
        state["step"] = "input_nominal_kas"
        prompt_step(chat_id, state)

    elif step == "input_nominal_kas":
        try:
            nom = abs(float(text.replace("$", "").replace(",", ".")))
            if state["tipe_kas"] == "WITHDRAW":
                nom = -nom
            state["nominal_kas"] = nom
            state["step"] = "input_catatan_kas"
            prompt_step(chat_id, state)
        except ValueError:
            bot.send_message(chat_id, "⚠️ Masukkan angka Dolar yang valid:")

    elif step == "input_catatan_kas":
        nom = state["nominal_kas"]
        if text.lower() == "lewati":
            catatan_kas = "Setoran Modal / Deposit" if state["tipe_kas"] == "DEPOSIT" else "Penarikan Dana / Withdraw"
        else:
            catatan_kas = text
        now_wib = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
        conn = get_db()
        conn.execute("INSERT INTO kas (tipe, nominal, waktu, catatan) VALUES (?, ?, ?, ?)", (state["tipe_kas"], nom, now_wib, catatan_kas))
        conn.commit()
        conn.close()

        user_states.pop(chat_id, None)
        stats = hitung_statistik()
        pesan = (
            f"✅ *{state['tipe_kas']} BERHASIL DICATAT*\n"
            f"• Nominal: *{format_usd(nom)}*\n"
            f"• Catatan: _{catatan_kas}_\n"
            f"• Saldo Terkini: *{format_usd(stats['saldo'])}*"
        )
        bot.send_message(chat_id, pesan, parse_mode="Markdown", reply_markup=main_menu())

    elif step == "input_target":
        try:
            target_baru = abs(float(text.replace("$", "").replace(",", ".")))
            conn = get_db()
            conn.execute("UPDATE settings SET value=? WHERE key='target_saldo'", (str(target_baru),))
            conn.commit()
            conn.close()
            user_states.pop(chat_id, None)
            bot.send_message(chat_id, f"🎯 Target saldo diperbarui menjadi *{format_usd(target_baru)}*!", parse_mode="Markdown", reply_markup=main_menu())
        except ValueError:
            bot.send_message(chat_id, "⚠️ Masukkan angka target yang valid:")


# ==============================================================================
# 4. MESIN KALKULASI STATISTIK & GRAFIK WEB
# ==============================================================================
def hitung_statistik():
    conn = get_db()
    trades = conn.execute("SELECT * FROM trades WHERE status='CLOSED' ORDER BY waktu_close ASC").fetchall()
    kas_list = conn.execute("SELECT * FROM kas ORDER BY waktu ASC").fetchall()
    target_row = conn.execute("SELECT value FROM settings WHERE key='target_saldo'").fetchone()
    conn.close()

    target = float(target_row["value"]) if target_row else TARGET_SALDO_AWAL
    total_kas = sum(k["nominal"] for k in kas_list)
    net_pnl = sum(t["pnl"] for t in trades)
    saldo = total_kas + net_pnl

    total_trades = len(trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] < 0]
    bes = [t["pnl"] for t in trades if t["pnl"] == 0]

    win_count, loss_count, be_count = len(wins), len(losses), len(bes)
    win_rate = round((win_count / total_trades * 100), 1) if total_trades > 0 else 0

    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (round(gross_profit, 2) if gross_profit > 0 else 0)

    avg_win = (gross_profit / win_count) if win_count > 0 else 0
    avg_loss = (gross_loss / loss_count) if loss_count > 0 else 0
    wl_ratio = round(avg_win / avg_loss, 2) if avg_loss > 0 else 0
    expectancy = round(net_pnl / total_trades, 2) if total_trades > 0 else 0

    equity_curve = []
    running_pnl = 0
    peak = 0
    max_dd = 0
    for t in trades:
        running_pnl += t["pnl"]
        if running_pnl > peak:
            peak = running_pnl
        dd = peak - running_pnl
        if dd > max_dd:
            max_dd = dd
        equity_curve.append({
            "label": t["waktu_close"][:10],
            "pnl": round(running_pnl, 2),
            "saldo": round(total_kas + running_pnl, 2)
        })

    max_dd_pct = round((max_dd / (total_kas + peak) * 100), 2) if (total_kas + peak) > 0 else 0

    cur_win, max_win, cur_loss, max_loss = 0, 0, 0, 0
    for t in trades:
        if t["pnl"] > 0:
            cur_win += 1
            cur_loss = 0
            max_win = max(max_win, cur_win)
        elif t["pnl"] < 0:
            cur_loss += 1
            cur_win = 0
            max_loss = max(max_loss, cur_loss)

    longs = [t for t in trades if t["arah"] == "Long"]
    shorts = [t for t in trades if t["arah"] == "Short"]
    long_win_rate = round(len([t for t in longs if t["pnl"] > 0]) / len(longs) * 100) if longs else 0
    short_win_rate = round(len([t for t in shorts if t["pnl"] > 0]) / len(shorts) * 100) if shorts else 0

    pair_map, sesi_map, harian_map, jam_map = {}, {}, {}, {}
    nama_hari = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]
    hari_map = {h: 0.0 for h in nama_hari}

    for t in trades:
        p = t["pair"]
        pair_map.setdefault(p, {"pair": p, "total": 0, "win": 0, "gp": 0.0, "gl": 0.0, "net": 0.0})
        pair_map[p]["total"] += 1
        pair_map[p]["net"] += t["pnl"]
        if t["pnl"] > 0:
            pair_map[p]["win"] += 1
            pair_map[p]["gp"] += t["pnl"]
        elif t["pnl"] < 0:
            pair_map[p]["gl"] += abs(t["pnl"])

        s = t["sesi"] or "NY"
        sesi_map[s] = round(sesi_map.get(s, 0.0) + t["pnl"], 2)

        tgl = t["waktu_close"][:10]
        harian_map.setdefault(tgl, {"tanggal": tgl, "trades": 0, "wins": 0, "pnl": 0.0})
        harian_map[tgl]["trades"] += 1
        harian_map[tgl]["pnl"] = round(harian_map[tgl]["pnl"] + t["pnl"], 2)
        if t["pnl"] > 0:
            harian_map[tgl]["wins"] += 1

        dt = datetime.strptime(t["waktu_close"], "%Y-%m-%d %H:%M:%S")
        h_idx = nama_hari[dt.weekday()]
        hari_map[h_idx] = round(hari_map[h_idx] + t["pnl"], 2)

        jam_str = f"{dt.hour:02d}:00"
        jam_map[jam_str] = round(jam_map.get(jam_str, 0.0) + t["pnl"], 2)

    pair_list = []
    for p, d in pair_map.items():
        wr = round(d["win"] / d["total"] * 100) if d["total"] > 0 else 0
        pf = round(d["gp"] / d["gl"], 2) if d["gl"] > 0 else (99.0 if d["gp"] > 0 else 0)
        pair_list.append({"pair": p, "total": d["total"], "win_rate": wr, "pf": pf, "net": round(d["net"], 2)})
    pair_list.sort(key=lambda x: x["net"], reverse=True)

    harian_list = sorted(harian_map.values(), key=lambda x: x["tanggal"], reverse=True)
    hari_terbaik = max(harian_list, key=lambda x: x["pnl"]) if harian_list else {"tanggal": "-", "pnl": 0.0}
    hari_terburuk = min(harian_list, key=lambda x: x["pnl"]) if harian_list else {"tanggal": "-", "pnl": 0.0}

    # Pengelompokan riwayat per transaksi berdasarkan bulan (YYYY-MM) & rekap tahunan
    current_ym = datetime.now(WIB).strftime("%Y-%m")
    current_year = datetime.now(WIB).strftime("%Y")
    monthly_groups = {}
    yearly_groups = {}

    for t in reversed(trades):
        ym = t["waktu_close"][:7]     # Contoh: "2026-12"
        yr = t["waktu_close"][:4]     # Contoh: "2026"
        pnl_val = round(t["pnl"], 2)

        if ym not in monthly_groups:
            monthly_groups[ym] = {
                "ym": ym,
                "tahun": yr,
                "label": format_nama_bulan(ym),
                "is_current": (ym == current_ym),
                "total_pnl": 0.0,
                "win_count": 0,
                "loss_count": 0,
                "total_count": 0,
                "trades": []
            }
        monthly_groups[ym]["total_pnl"] = round(monthly_groups[ym]["total_pnl"] + pnl_val, 2)
        monthly_groups[ym]["total_count"] += 1
        if pnl_val > 0:
            monthly_groups[ym]["win_count"] += 1
        elif pnl_val < 0:
            monthly_groups[ym]["loss_count"] += 1

        monthly_groups[ym]["trades"].append({
            "id": t["id"],
            "waktu_close": t["waktu_close"],
            "pair": t["pair"],
            "kategori": t["kategori"] or "-",
            "broker": t["broker"] or "-",
            "arah": t["arah"],
            "lot": t["lot"],
            "entry_price": t["entry_price"],
            "hasil": t["hasil"],
            "pnl": pnl_val,
            "catatan": t["catatan"] if "catatan" in t.keys() and t["catatan"] else "-"
        })

        if yr not in yearly_groups:
            yearly_groups[yr] = {
                "tahun": yr,
                "total_pnl": 0.0,
                "win_count": 0,
                "loss_count": 0,
                "total_count": 0,
                "months": set()
            }
        yearly_groups[yr]["total_pnl"] = round(yearly_groups[yr]["total_pnl"] + pnl_val, 2)
        yearly_groups[yr]["total_count"] += 1
        yearly_groups[yr]["months"].add(ym)
        if pnl_val > 0:
            yearly_groups[yr]["win_count"] += 1
        elif pnl_val < 0:
            yearly_groups[yr]["loss_count"] += 1

    # Pastikan bulan berjalan selalu muncul (meski masih 0 transaksi di awal bulan baru)
    if current_ym not in monthly_groups:
        monthly_groups[current_ym] = {
            "ym": current_ym,
            "tahun": current_year,
            "label": format_nama_bulan(current_ym),
            "is_current": True,
            "total_pnl": 0.0,
            "win_count": 0,
            "loss_count": 0,
            "total_count": 0,
            "trades": []
        }

    if current_year not in yearly_groups:
        yearly_groups[current_year] = {
            "tahun": current_year,
            "total_pnl": 0.0,
            "win_count": 0,
            "loss_count": 0,
            "total_count": 0,
            "months": {current_ym}
        }

    # Hitung win rate per bulan & per tahun
    for m_obj in monthly_groups.values():
        cnt = m_obj["total_count"]
        m_obj["win_rate"] = round((m_obj["win_count"] / cnt * 100), 1) if cnt > 0 else 0.0

    yearly_summary_list = []
    for yr, y_obj in sorted(yearly_groups.items(), key=lambda x: x[0], reverse=True):
        cnt = y_obj["total_count"]
        wr = round((y_obj["win_count"] / cnt * 100), 1) if cnt > 0 else 0.0
        yearly_summary_list.append({
            "tahun": yr,
            "total_pnl": y_obj["total_pnl"],
            "win_count": y_obj["win_count"],
            "loss_count": y_obj["loss_count"],
            "total_count": cnt,
            "win_rate": wr,
            "jumlah_bulan": len(y_obj["months"])
        })

    # Urutkan dari bulan terbaru ke bulan terlama (untuk digeser)
    monthly_trades_list = sorted(monthly_groups.values(), key=lambda x: x["ym"], reverse=True)

    skor_wr = min(win_rate, 100)
    skor_pf = min(profit_factor * 35, 100)
    skor_dd = max(100 - (max_dd_pct * 5), 0)
    skor_wl = min(wl_ratio * 50, 100)
    skor_konsistensi = min(total_trades * 5, 100)
    skor_total = round((skor_wr + skor_pf + skor_dd + skor_wl + skor_konsistensi) / 5, 2)

    progres_target = round((saldo / target * 100), 2) if target > 0 else 0

    # Riwayat mutasi Deposit / Withdraw khusus
    kas_history_list = []
    for k in reversed(kas_list):
        tipe_k = (k["tipe"] or "DEPOSIT").upper()
        nom_k = float(k["nominal"] or 0.0)
        cat_k = k["catatan"] if "catatan" in k.keys() and k["catatan"] else (
            "Setoran Modal / Deposit" if nom_k >= 0 else "Penarikan Dana / Withdraw"
        )
        kas_history_list.append({
            "id": k["id"],
            "tipe": tipe_k,
            "nominal": round(nom_k, 2),
            "waktu": k["waktu"] or "-",
            "catatan": cat_k,
            "arah_saldo": "BERTAMBAH (DEPOSIT)" if nom_k >= 0 else "BERKURANG (WITHDRAW)"
        })

    # Riwayat lengkap perubahan saldo (Deposit, Withdraw, Profit/Loss Trade)
    mutasi_events = []
    for k in kas_list:
        nom_k = float(k["nominal"] or 0.0)
        is_dep = nom_k >= 0
        mutasi_events.append({
            "waktu": k["waktu"] or "0000-00-00 00:00:00",
            "jenis": "DEPOSIT" if is_dep else "WITHDRAW",
            "sumber": "Deposit Dana" if is_dep else "Withdraw / Penarikan Dana",
            "perubahan": round(nom_k, 2),
            "efek_saldo": "BERTAMBAH (Karena Deposit)" if is_dep else "BERKURANG (Karena Withdraw)"
        })

    for t in trades:
        pnl_t = float(t["pnl"] or 0.0)
        if pnl_t > 0:
            efek = "BERTAMBAH (Karena Profit Trade)"
        elif pnl_t < 0:
            efek = "BERKURANG (Karena Loss Trade)"
        else:
            efek = "TETAP (Impas / BE)"
        mutasi_events.append({
            "waktu": t["waktu_close"] or t["waktu_open"] or "0000-00-00 00:00:00",
            "jenis": f"TRADE ({t['pair']})",
            "sumber": f"#{t['id']} {t['pair']} {t['arah']} ({t['broker'] or '-'})",
            "perubahan": round(pnl_t, 2),
            "efek_saldo": efek
        })

    mutasi_events.sort(key=lambda x: x["waktu"])
    running_bal = 0.0
    for ev in mutasi_events:
        running_bal = round(running_bal + ev["perubahan"], 2)
        ev["saldo_setelah"] = running_bal

    mutasi_saldo_list = list(reversed(mutasi_events))

    total_deposit = round(sum(float(k["nominal"] or 0.0) for k in kas_list if float(k["nominal"] or 0.0) > 0), 2)
    total_withdraw = round(abs(sum(float(k["nominal"] or 0.0) for k in kas_list if float(k["nominal"] or 0.0) < 0)), 2)

    return {
        "brand": NAMA_BRAND,
        "gaya": GAYA_TRADING,
        "tanggal_hari_ini": datetime.now(WIB).strftime("%A, %d %b %Y - %H:%M WIB").upper(),
        "saldo": saldo,
        "total_kas": total_kas,
        "total_deposit": total_deposit,
        "total_withdraw": total_withdraw,
        "target": target,
        "progres_target": min(progres_target, 100),
        "progres_target_raw": progres_target,
        "net_pnl": net_pnl,
        "win_rate": win_rate,
        "win_count": win_count,
        "loss_count": loss_count,
        "be_count": be_count,
        "profit_factor": profit_factor,
        "expectancy": expectancy,
        "wl_ratio": wl_ratio,
        "total_trades": total_trades,
        "hari_trading": len(harian_list),
        "hari_terbaik": hari_terbaik,
        "hari_terburuk": hari_terburuk,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "max_dd": max_dd,
        "max_dd_pct": max_dd_pct,
        "win_streak": cur_win,
        "max_win_streak": max_win,
        "max_loss_streak": max_loss,
        "long_count": len(longs),
        "short_count": len(shorts),
        "long_pct": round(len(longs) / total_trades * 100) if total_trades else 0,
        "short_pct": round(len(shorts) / total_trades * 100) if total_trades else 0,
        "long_wr": long_win_rate,
        "short_wr": short_win_rate,
        "skor_total": skor_total,
        "radar": [round(skor_pf, 1), round(skor_konsistensi, 1), round(skor_dd, 1), round(skor_wr, 1), round(skor_wl, 1)],
        "equity_curve": equity_curve,
        "pair_list": pair_list,
        "sesi_map": sesi_map,
        "hari_map": hari_map,
        "jam_map": dict(sorted(jam_map.items())),
        "harian_list": harian_list,
        "monthly_trades_list": monthly_trades_list,
        "yearly_summary_list": yearly_summary_list,
        "kas_history_list": kas_history_list,
        "mutasi_saldo_list": mutasi_saldo_list
    }


@app.route("/")
def index():
    stats = hitung_statistik()
    return render_template("index.html", stats=stats)


@app.route("/api/stats")
def api_stats():
    return jsonify(hitung_statistik())


@app.route("/export/trades.csv")
def export_trades_csv():
    import csv, io
    from flask import Response
    conn = get_db()
    rows = conn.execute("SELECT * FROM trades ORDER BY id DESC").fetchall()
    conn.close()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["id", "kategori", "broker", "pair", "arah", "lot", "entry_price", "status", "hasil", "pnl", "waktu_open", "waktu_close", "sesi", "catatan"])
    for r in rows:
        cat_val = r["catatan"] if "catatan" in r.keys() else ""
        writer.writerow([r["id"], r["kategori"], r["broker"], r["pair"], r["arah"], r["lot"], r["entry_price"], r["status"], r["hasil"], r["pnl"], r["waktu_open"], r["waktu_close"], r["sesi"], cat_val])
    return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=riwayat_trades.csv"})


@app.route("/export/mutasi.csv")
def export_mutasi_csv():
    import csv, io
    from flask import Response
    stats = hitung_statistik()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["waktu", "sumber_transaksi", "penyebab_perubahan_saldo", "perubahan_usd", "saldo_setelahnya_usd"])
    for m in stats["mutasi_saldo_list"]:
        writer.writerow([m["waktu"], m["sumber"], m["efek_saldo"], m["perubahan"], m["saldo_setelah"]])
    return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=jejak_perubahan_saldo.csv"})


# ==============================================================================
# 5. ENDPOINT WEBHOOK TELEGRAM & INISIALISASI
# ==============================================================================
WEBHOOK_PATH = f"/webhook/{TELEGRAM_BOT_TOKEN}"


@app.route(WEBHOOK_PATH, methods=["POST"])
def receive_webhook():
    if request.headers.get("content-type") == "application/json":
        json_string = request.get_data().decode("utf-8")
        update = telebot.types.Update.de_json(json_string)
        bot.process_new_updates([update])
        return "", 200
    else:
        abort(403)


@app.route("/set-webhook")
def manual_set_webhook():
    domain = RAILWAY_DOMAIN or request.host
    webhook_url = f"https://{domain}{WEBHOOK_PATH}"
    bot.remove_webhook()
    time.sleep(0.5)
    sukses = bot.set_webhook(url=webhook_url)
    return jsonify({"status": "ok" if sukses else "gagal", "webhook_url": webhook_url})


def setup_webhook_otomatis():
    if RAILWAY_DOMAIN:
        webhook_url = f"https://{RAILWAY_DOMAIN}{WEBHOOK_PATH}"
        try:
            bot.remove_webhook()
            time.sleep(0.5)
            bot.set_webhook(url=webhook_url)
            print(f"✅ Webhook aktif di: {webhook_url}")
        except Exception as e:
            print(f"⚠️ Gagal mengatur webhook otomatis: {e}")


init_db()
setup_webhook_otomatis()

if __name__ == "__main__":
    print(f"🌐 Web Dashboard aktif di http://0.0.0.0:{PORT_WEB}")
    app.run(host="0.0.0.0", port=PORT_WEB, debug=False)
