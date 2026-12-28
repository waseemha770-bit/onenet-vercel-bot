import os
import re
from datetime import datetime, timezone
from flask import Flask, request, jsonify
import requests
from pymongo import MongoClient, ASCENDING

app = Flask(__name__)

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
MONGODB_URI = os.environ.get("MONGODB_URI", "").strip()
MONGODB_DB = os.environ.get("MONGODB_DB", "one_net_bot").strip()
ADMIN_IDS = {
    int(x.strip())
    for x in os.environ.get("ADMIN_TELEGRAM_IDS", "").split(",")
    if x.strip().isdigit()
}

SUPPORT_PHONE = "771954200"
PACKAGES_TEXT = (
    "📦 *باقات شبكة ONE NET:*\n"
    "• باقة 300 ميجابايت: *100 ريال* (5 ساعات)\n"
    "• باقة 700 ميجابايت: *200 ريال* (11 ساعة)\n"
    f"📞 للشكاوى والدعم: `{SUPPORT_PHONE}`"
)

_mongo_client = None


def get_db():
    global _mongo_client
    if not MONGODB_URI:
        return None
    if _mongo_client is None:
        _mongo_client = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=5000)
    db = _mongo_client[MONGODB_DB]
    db.cards.create_index([("code", ASCENDING)], unique=True)
    return db


def telegram_api(method: str, payload: dict):
    if not BOT_TOKEN:
        return None
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    try:
        resp = requests.post(url, json=payload, timeout=10)
        return resp.json()
    except Exception:
        return None


def send_message(chat_id: int, text: str, reply_markup: dict = None):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "Markdown",
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return telegram_api("sendMessage", payload)


def main_keyboard(is_admin: bool = False):
    rows = [
        [{"text": "🎟️ فحص كرت"}, {"text": "📦 الباقات والأسعار"}],
        [{"text": "🛠️ إرسال شكوى"}, {"text": "📞 الدعم الفني"}],
    ]
    if is_admin:
        rows.append([{"text": "➕ إضافة كرت"}, {"text": "📊 إحصائيات الكروت"}])
    return {"keyboard": rows, "resize_keyboard": True}


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def format_card_status(doc: dict) -> str:
    status_map = {
        "unused": "🟢 غير مستخدم (جاهز)",
        "active": "🔵 شغال حالياً",
        "expired": "🔴 منتهي / مستهلك",
    }
    status = status_map.get(doc.get("status", "unused"), doc.get("status", "غير معروف"))
    pkg = doc.get("package", "غير محدد")
    return (
        f"🎟️ *الكرت:* `{doc.get('code')}`\n"
        f"📌 *الحالة:* {status}\n"
        f"📦 *الباقة:* {pkg}"
    )


@app.route("/health", methods=["GET"])
def health():
    db = get_db()
    return jsonify({"ok": True, "db_connected": db is not None})


@app.route("/api/webhook", methods=["POST"])
def webhook():
    if WEBHOOK_SECRET:
        header_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if header_secret != WEBHOOK_SECRET:
            return jsonify({"ok": False, "error": "unauthorized"}), 403

    update = request.get_json(silent=True) or {}
    message = update.get("message") or update.get("edited_message")
    if not message:
        return jsonify({"ok": True})

    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    chat_id = chat.get("id")
    user_id = sender.get("id")
    text = (message.get("text") or "").strip()

    if not chat_id or not text:
        return jsonify({"ok": True})

    db = get_db()
    admin_flag = is_admin(user_id or 0)

    state_doc = db.user_states.find_one({"user_id": user_id}) if db is not None else None
    pending_action = state_doc.get("action") if state_doc else None

    if text in ("/start", "إلغاء"):
        if db is not None:
            db.user_states.delete_one({"user_id": user_id})
        send_message(
            chat_id,
            "أهلاً بك في بوت شبكة *ONE NET*.\nاختر من الأزرار بالأسفل أو أرسل رقم الكرت مباشرة لفحصه.",
            main_keyboard(admin_flag),
        )
        return jsonify({"ok": True})

    if pending_action == "await_check_card":
        if db is not None:
            db.user_states.delete_one({"user_id": user_id})
        code = re.sub(r"\D", "", text)
        if not code:
            send_message(chat_id, "اكتب رقم الكرت (أرقام فقط).", main_keyboard(admin_flag))
            return jsonify({"ok": True})
        doc = db.cards.find_one({"code": code}) if db is not None else None
        if not doc:
            send_message(chat_id, f"رقم الكرت `{code}` غير مسجل في قاعدة البيانات.", main_keyboard(admin_flag))
        else:
            send_message(chat_id, format_card_status(doc), main_keyboard(admin_flag))
        return jsonify({"ok": True})

    if pending_action == "await_complaint":
        if db is not None:
            db.complaints.insert_one({
                "user_id": user_id,
                "username": sender.get("username", ""),
                "text": text,
                "created_at": datetime.now(timezone.utc),
            })
            db.user_states.delete_one({"user_id": user_id})
        for aid in ADMIN_IDS:
            send_message(aid, f"🛠️ *شكوى جديدة*\nمن: `{user_id}`\nالنص: {text}")
        send_message(chat_id, "تم استلام شكواك وإرسالها للدعم الفني.", main_keyboard(admin_flag))
        return jsonify({"ok": True})

    if pending_action == "await_add_card" and admin_flag:
        parts = text.split()
        code = re.sub(r"\D", "", parts[0]) if parts else ""
        pkg = " ".join(parts[1:]) if len(parts) > 1 else "باقة 300 ميجابايت - 100 ريال"
        if db is not None:
            db.user_states.delete_one({"user_id": user_id})
        if not code:
            send_message(chat_id, "صيغة غير صحيحة. مثال: `12345678 باقة 700 ميجابايت`", main_keyboard(admin_flag))
            return jsonify({"ok": True})
        if db is not None:
            db.cards.update_one(
                {"code": code},
                {"$setOnInsert": {"code": code, "package": pkg, "status": "unused", "created_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
        send_message(chat_id, f"✅ تم حفظ الكرت `{code}` ({pkg}).", main_keyboard(admin_flag))
        return jsonify({"ok": True})

    if text == "🎟️ فحص كرت" or text.startswith("/check"):
        parts = text.split()
        if len(parts) > 1 and db is not None:
            code = re.sub(r"\D", "", parts[1])
            doc = db.cards.find_one({"code": code})
            send_message(chat_id, format_card_status(doc) if doc else f"الكرت `{code}` غير موجود.", main_keyboard(admin_flag))
        else:
            if db is not None:
                db.user_states.update_one({"user_id": user_id}, {"$set": {"action": "await_check_card"}}, upsert=True)
            send_message(chat_id, "أرسل رقم الكرت الآن لفحص حالته:")
        return jsonify({"ok": True})

    if text == "📦 الباقات والأسعار" or text.startswith("/packages"):
        send_message(chat_id, PACKAGES_TEXT, main_keyboard(admin_flag))
        return jsonify({"ok": True})

    if text == "📞 الدعم الفني" or text.startswith("/support"):
        send_message(chat_id, f"📞 للتواصل والشكاوى على مدار الساعة: `{SUPPORT_PHONE}`", main_keyboard(admin_flag))
        return jsonify({"ok": True})

    if text == "🛠️ إرسال شكوى" or text.startswith("/complaint"):
        if db is not None:
            db.user_states.update_one({"user_id": user_id}, {"$set": {"action": "await_complaint"}}, upsert=True)
        send_message(chat_id, "اكتب وصف المشكلة أو رقم الكرت الذي يواجه خللاً:")
        return jsonify({"ok": True})

    if admin_flag and (text == "➕ إضافة كرت" or text.startswith("/addcard")):
        if db is not None:
            db.user_states.update_one({"user_id": user_id}, {"$set": {"action": "await_add_card"}}, upsert=True)
        send_message(chat_id, "أرسل: `رقم_الكرت اسم_الباقة` (مثال: `99887766 باقة 300 ميجابايت`)")
        return jsonify({"ok": True})

    if admin_flag and text == "📊 إحصائيات الكروت":
        if db is None:
            send_message(chat_id, "قاعدة البيانات غير متصلة.", main_keyboard(admin_flag))
            return jsonify({"ok": True})
        total = db.cards.count_documents({})
        unused = db.cards.count_documents({"status": "unused"})
        active = db.cards.count_documents({"status": "active"})
        complaints = db.complaints.count_documents({})
        send_message(
            chat_id,
            f"📊 *إحصائيات ONE NET:*\n• إجمالي الكروت: {total}\n• غير مستخدمة: {unused}\n• نشطة: {active}\n• الشكاوى المسجلة: {complaints}",
            main_keyboard(admin_flag),
        )
        return jsonify({"ok": True})

    if re.fullmatch(r"\d{4,20}", text) and db is not None:
        doc = db.cards.find_one({"code": text})
        send_message(chat_id, format_card_status(doc) if doc else f"رقم الكرت `{text}` غير مسجل.", main_keyboard(admin_flag))
        return jsonify({"ok": True})

    send_message(chat_id, "لم أفهم طلبك. استخدم الأزرار بالأسفل أو أرسل `/start`.", main_keyboard(admin_flag))
    return jsonify({"ok": True})
