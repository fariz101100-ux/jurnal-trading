import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from flask import Flask, render_template, jsonify
import telebot
from telebot import types

# ==============================================================================
# 1. KONFIGURASI UTAMA (GANTI BAGIAN INI SAJA)
# ==============================================================================
TELEGRAM_BOT_TOKEN = "9011434124:AAEDYMdXVkYfj3c1093Iepo0p83DDWCizqY"
TELEGRAM_CHAT_ID   = "6851320562"
NAMA_BRAND         = "JURNAL TRADING MAS AJI ( JTMA )"
GAYA_TRADING       = "SCALPING"
TARGET_SALDO_AWAL  = 1000.00  # Target saldo awal ($1,000.00)
PORT_WEB           = int(os.environ.get("PORT", 8080))
# ==============================================================================

WIB = timezone(timedelta(hours=7))
DB_NAME = "trading_journal.db"

app = Flask(__name__)
bot = telebot.TeleBot(TELEGRAM_BOT_TOKEN)
user_states = {}  # Menyimpan alur input sementara per user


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
        types.KeyboardButton("🎯 Ubah Target Saldo")
    )
    return markup


def is_authorized(message):
    if str(TELEGRAM_CHAT_ID) == "ISI_ID_AKUN_TELEGRAM_ANDA_DISINI":
        return True
    return str(message.chat.id) == str(TELEGRAM_CHAT_ID)


@bot.message_handler(commands=['start', 'menu'])
def cmd_start(message):
    if not is_authorized(message):
        bot.reply_to(message, f"⛔ Akses ditolak. ID Anda: `{message.chat.id}`", parse_mode="Markdown")
        return
    user_states.pop(message.chat.id, None)
    bot.send_message(
        message.chat.id,
        f"👋 Selamat datang di *{NAMA_BRAND}*!
"
        f"ID Akun Anda: `{message.chat.id}`

"
        "Silakan pilih menu di bawah untuk mencatat transaksi atau melihat laporan:",
        parse_mode="Markdown",
        reply_markup=main_menu()
    )


@bot.message_handler(func=lambda m: m.text in ["🟢 Trade Long (Buy)", "🔴 Trade Short (Sell)"])
def start_trade(message):
    if not is_authorized(message): return
    arah = "Long" if "Long" in message.text else "Short"
    user_states[message.chat.id] = {"step": "pilih_kategori", "arah": arah}

    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=3)
    markup.add("Forex", "Crypto", "Index", "Saham", "Komoditas", "❌ Batal")
    bot.send_message(message.chat.id, f"📌 Arah: *{arah}*
Pilih kategori instrumen:", parse_mode="Markdown", reply_markup=markup)


@bot.message_handler(func=lambda m: m.text == "✅ Update Hasil Trade")
def list_open_trades(message):
    if not is_authorized(message): return
    conn = get_db()
    opens = conn.execute("SELECT * FROM trades WHERE status = 'OPEN' ORDER BY id DESC").fetchall()
    conn.close()

    if not opens:
        bot.send_message(message.chat.id, "ℹ️ Tidak ada posisi *OPEN* saat ini. Silakan catat trade baru terlebih dahulu.", parse_mode="Markdown", reply_markup=main_menu())
        return

    markup = types.InlineKeyboardMarkup(row_width=1)
    for t in opens:
        label = f"#{t['id']} | {t['pair']} ({t['arah']} {t['lot']} lot) @ {t['entry_price']} [{t['broker']}]"
        markup.add(types.InlineKeyboardButton(label, callback_data=f"close_{t['id']}"))
    bot.send_message(message.chat.id, "📋 Pilih posisi yang ingin di-update hasilnya:", reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data.startswith("close_"))
def callback_select_trade(call):
    trade_id = int(call.data.split("_")[1])
    user_states[call.message.chat.id] = {"step": "input_pnl", "trade_id": trade_id}
    bot.answer_callback_query(call.id)
    bot.send_message(
        call.message.chat.id,
        f"💰 Masukkan hasil **Profit / Loss (dalam USD $)** untuk Trade #{trade_id}:

"
        "• Jika Profit ketik angka positif, contoh: `25.50` atau `100`
"
        "• Jika Loss ketik tanda minus, contoh: `-12.30`
"
        "• Jika Impas (BE) ketik: `0`",
        parse_mode="Markdown",
        reply_markup=types.ReplyKeyboardRemove()
    )


@bot.message_handler(func=lambda m: m.text == "💳 Deposit / Withdraw")
def start_kas(message):
    if not is_authorized(message): return
    user_states[message.chat.id] = {"step": "pilih_kas"}
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add("📥 Deposit", "📤 Withdraw", "❌ Batal")
    bot.send_message(message.chat.id, "Pilih jenis transaksi dana:", reply_markup=markup)


@bot.message_handler(func=lambda m: m.text == "🎯 Ubah Target Saldo")
def start_target(message):
    if not is_authorized(message): return
    user_states[message.chat.id] = {"step": "input_target"}
    bot.send_message(message.chat.id, "🎯 Masukkan nominal **Target Saldo** baru dalam USD $ (contoh: `1000` atau `2500.50`):", parse_mode="Markdown")


@bot.message_handler(func=lambda m: m.text == "📊 Laporan Harian & Web")
def send_summary(message):
    if not is_authorized(message): return
    stats = hitung_statistik()
    teks = (
        f"📊 *RINGKASAN PERFORMA {NAMA_BRAND}*
"
        f"━━━━━━━━━━━━━━━━━━━━
"
        f"💵 *Saldo Saat Ini:* {format_usd(stats['saldo'])}
"
        f"🎯 *Target Saldo:* {format_usd(stats['target'])} ({stats['progres_target_raw']}%)
"
        f"📈 *Profit Bersih:* {format_usd(stats['net_pnl'])}
"
        f"🏆 *Win Rate:* {stats['win_rate']}% ({stats['win_count']}W / {stats['loss_count']}L / {stats['be_count']}BE)
"
        f"⚖️ *Profit Factor:* {stats['profit_factor']}
"
        f"🔥 *Streak Disiplin:* {stats['win_streak']}x Menang Beruntun
"
        f"━━━━━━━━━━━━━━━━━━━━
"
        f"🌐 Silakan cek halaman Web Dashboard Anda untuk melihat grafik terbaru."
    )
    bot.send_message(message.chat.id, teks, parse_mode="Markdown", reply_markup=main_menu())


@bot.message_handler(func=lambda m: True)
def handle_steps(message):
    if not is_authorized(message): return
    chat_id = message.chat.id
    text = message.text.strip()

    if text == "❌ Batal":
        user_states.pop(chat_id, None)
        bot.send_message(chat_id, "Dibatalkan.", reply_markup=main_menu())
        return

    state = user_states.get(chat_id)
    if not state:
        bot.send_message(chat_id, "Silakan pilih menu di bawah:", reply_markup=main_menu())
        return

    step = state.get("step")

    # --- ALUR CATAT TRADE ---
    if step == "pilih_kategori":
        state["kategori"] = text
        state["step"] = "pilih_broker"
        markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
        markup.add("MT5 Finex", "MT5 Exness", "MT5 HFM", "Broker Lain", "❌ Batal")
        bot.send_message(chat_id, "🏦 Pilih Akun / Broker:", reply_markup=markup)

    elif step == "pilih_broker":
        state["broker"] = text
        state["step"] = "input_pair"
        markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=3)
        markup.add("EURUSD", "XAUUSD", "GBPUSD", "US100", "BTCUSD", "USDJPY", "❌ Batal")
        bot.send_message(chat_id, "💱 Pilih atau ketik *Pair / Simbol* (misal: `EURUSD`, `XAUUSD`, `BTCUSD`):", parse_mode="Markdown", reply_markup=markup)

    elif step == "input_pair":
        state["pair"] = text.upper()
        state["step"] = "input_lot"
        markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=4)
        markup.add("0.01", "0.02", "0.05", "0.10", "0.50", "1.00", "❌ Batal")
        bot.send_message(chat_id, "📏 Pilih atau ketik ukuran **Lot**:", parse_mode="Markdown", reply_markup=markup)

    elif step == "input_lot":
        try:
            state["lot"] = float(text.replace(",", "."))
            state["step"] = "input_entry"
            bot.send_message(chat_id, "🎯 Ketik **Harga Entry** (contoh: `1.08540` atau `2650.50`):", parse_mode="Markdown", reply_markup=types.ReplyKeyboardRemove())
        except ValueError:
            bot.send_message(chat_id, "⚠️ Format lot salah. Masukkan angka seperti `0.01`:")

    elif step == "input_entry":
        now_wib = datetime.now(WIB)
        sesi = deteksi_sesi(now_wib)
        conn = get_db()
        conn.execute("""
            INSERT INTO trades (kategori, broker, pair, arah, lot, entry_price, status, waktu_open, sesi)
            VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?, ?)
        """, (state["kategori"], state["broker"], state["pair"], state["arah"], state["lot"], text, now_wib.strftime("%Y-%m-%d %H:%M:%S"), sesi))
        conn.commit()
        conn.close()

        user_states.pop(chat_id, None)
        bot.send_message(
            chat_id,
            f"✅ *POSISI TERCATAT (OPEN)*
"
            f"• Instrumen: *{state['pair']}* ({state['kategori']})
"
            f"• Akun: {state['broker']}
"
            f"• Arah: *{state['arah']}* | Lot: *{state['lot']}*
"
            f"• Entry: `{text}` | Sesi: *{sesi}*

"
            "Klik *✅ Update Hasil Trade* jika posisi sudah ditutup.",
            parse_mode="Markdown",
            reply_markup=main_menu()
        )

    # --- ALUR UPDATE PNL ---
    elif step == "input_pnl":
        try:
            pnl = float(text.replace("$", "").replace(",", "."))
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
            bot.send_message(
                chat_id,
                f"🏁 *TRADE #{state['trade_id']} SELESAI*
"
                f"• Hasil: *{ikon}* ({format_usd(pnl)})
"
                f"• Saldo Terbaru: *{format_usd(stats['saldo'])}*
"
                f"• Progres Target: *{stats['progres_target_raw']}%*

"
                "Grafik Web Dashboard telah diperbarui otomatis!",
                parse_mode="Markdown",
                reply_markup=main_menu()
            )
        except ValueError:
            bot.send_message(chat_id, "⚠️ Masukkan angka nominal USD yang valid (contoh: `25.50` atau `-10.00`):")

    # --- ALUR DEPOSIT / WITHDRAW ---
    elif step == "pilih_kas":
        if text not in ["📥 Deposit", "📤 Withdraw"]:
            bot.send_message(chat_id, "Pilih tombol Deposit atau Withdraw.")
            return
        state["tipe_kas"] = "DEPOSIT" if "Deposit" in text else "WITHDRAW"
        state["step"] = "input_nominal_kas"
        bot.send_message(chat_id, f"Masukkan nominal **{state['tipe_kas']}** dalam USD $ (contoh: `100` atau `250.50`):", parse_mode="Markdown", reply_markup=types.ReplyKeyboardRemove())

    elif step == "input_nominal_kas":
        try:
            nom = abs(float(text.replace("$", "").replace(",", ".")))
            if state["tipe_kas"] == "WITHDRAW":
                nom = -nom
            now_wib = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
            conn = get_db()
            conn.execute("INSERT INTO kas (tipe, nominal, waktu) VALUES (?, ?, ?)", (state["tipe_kas"], nom, now_wib))
            conn.commit()
            conn.close()

            user_states.pop(chat_id, None)
            stats = hitung_statistik()
            bot.send_message(
                chat_id,
                f"✅ *{state['tipe_kas']} BERHASIL DICATAT*
"
                f"• Nominal: *{format_usd(nom)}*
"
                f"• Saldo Terkini: *{format_usd(stats['saldo'])}*",
                parse_mode="Markdown",
                reply_markup=main_menu()
            )
        except ValueError:
            bot.send_message(chat_id, "⚠️ Masukkan angka USD yang valid:")

    # --- ALUR TARGET SALDO ---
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
            bot.send_message(chat_id, "⚠️ Masukkan angka target USD yang valid:")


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

    # Kurva ekuitas & Drawdown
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

    # Streak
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

    # Long vs Short
    longs = [t for t in trades if t["arah"] == "Long"]
    shorts = [t for t in trades if t["arah"] == "Short"]
    long_win_rate = round(len([t for t in longs if t["pnl"] > 0]) / len(longs) * 100) if longs else 0
    short_win_rate = round(len([t for t in shorts if t["pnl"] > 0]) / len(shorts) * 100) if shorts else 0

    # Per Pair, Per Sesi, Per Hari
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
        sesi_map[s] = sesi_map.get(s, 0.0) + t["pnl"]

        tgl = t["waktu_close"][:10]
        harian_map.setdefault(tgl, {"tanggal": tgl, "trades": 0, "wins": 0, "pnl": 0.0})
        harian_map[tgl]["trades"] += 1
        harian_map[tgl]["pnl"] += t["pnl"]
        if t["pnl"] > 0:
            harian_map[tgl]["wins"] += 1

        dt = datetime.strptime(t["waktu_close"], "%Y-%m-%d %H:%M:%S")
        h_idx = nama_hari[dt.weekday()]
        hari_map[h_idx] += t["pnl"]

        jam_str = f"{dt.hour:02d}:00"
        jam_map[jam_str] = jam_map.get(jam_str, 0.0) + t["pnl"]

    pair_list = []
    for p, d in pair_map.items():
        wr = round(d["win"] / d["total"] * 100) if d["total"] > 0 else 0
        pf = round(d["gp"] / d["gl"], 2) if d["gl"] > 0 else (99.0 if d["gp"] > 0 else 0)
        pair_list.append({"pair": p, "total": d["total"], "win_rate": wr, "pf": pf, "net": round(d["net"], 2)})
    pair_list.sort(key=lambda x: x["net"], reverse=True)

    harian_list = sorted(harian_map.values(), key=lambda x: x["tanggal"], reverse=True)
    hari_terbaik = max(harian_list, key=lambda x: x["pnl"]) if harian_list else {"tanggal": "-", "pnl": 0.0}
    hari_terburuk = min(harian_list, key=lambda x: x["pnl"]) if harian_list else {"tanggal": "-", "pnl": 0.0}

    # Skor Trading (0-100)
    skor_wr = min(win_rate, 100)
    skor_pf = min(profit_factor * 35, 100)
    skor_dd = max(100 - (max_dd_pct * 5), 0)
    skor_wl = min(wl_ratio * 50, 100)
    skor_konsistensi = min(total_trades * 5, 100)
    skor_total = round((skor_wr + skor_pf + skor_dd + skor_wl + skor_konsistensi) / 5, 2)

    progres_target = round((saldo / target * 100), 2) if target > 0 else 0

    return {
        "brand": NAMA_BRAND,
        "gaya": GAYA_TRADING,
        "tanggal_hari_ini": datetime.now(WIB).strftime("%A, %d %b %Y").upper(),
        "saldo": round(saldo, 2),
        "total_kas": round(total_kas, 2),
        "target": round(target, 2),
        "progres_target": min(progres_target, 100),
        "progres_target_raw": progres_target,
        "net_pnl": round(net_pnl, 2),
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
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "max_dd": round(max_dd, 2),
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
        "harian_list": harian_list
    }


@app.route("/")
def index():
    stats = hitung_statistik()
    return render_template("index.html", stats=stats)


@app.route("/api/stats")
def api_stats():
    return jsonify(hitung_statistik())


# ==============================================================================
# 5. MENJALANKAN WEB & BOT SECARA BERSAMAAN
# ==============================================================================
def run_bot():
    print("🤖 Bot Telegram berjalan...")
    while True:
        try:
            bot.infinity_polling(timeout=60, long_polling_timeout=60)
        except Exception as e:
            print(f"Koneksi bot terputus, mencoba ulang dalam 5 detik... ({e})")
            time.sleep(5)


init_db()
t = threading.Thread(target=run_bot, daemon=True)
t.start()

if __name__ == "__main__":
    print(f"🌐 Web Dashboard aktif di http://0.0.0.0:{PORT_WEB}")
    app.run(host="0.0.0.0", port=PORT_WEB, debug=False)
