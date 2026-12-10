"""Food Bridge - Streamlit + Python + MySQL
"Don't waste food when someone is waiting for a meal."
Run:  streamlit run app.py
"""
import hashlib
import hmac
import html
import os
import secrets
from datetime import datetime, timedelta
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import pandas as pd
import pymysql
import streamlit as st

DB = dict(
    host=os.getenv("MYSQL_HOST", "localhost"),
    port=int(os.getenv("MYSQL_PORT", "3306")),
    user=os.getenv("MYSQL_USER", "foodbridge"),
    password=os.getenv("MYSQL_PASSWORD", "foodbridge123"),
    database=os.getenv("MYSQL_DATABASE", "foodbridge"),
    charset="utf8mb4",
    cursorclass=pymysql.cursors.DictCursor,
)

DONOR, NEEDY, FEEDER = "Donor", "Person / NGO in need", "Animal Feeder"
ROLES = [DONOR, NEEDY, FEEDER]
ICON = {DONOR: "🎁", NEEDY: "🤝", FEEDER: "🐕"}
FOR_LABEL = {"People": "🍽️ People", "Animals": "🐕 Animals", "Both": "🍽️🐕 People and animals"}
DEMO_PASSWORD = "demo123"

# Table names start with "fb_" so they never clash with another app in the same database.
SCHEMA = [
    """CREATE TABLE IF NOT EXISTS fb_users (
        id INT AUTO_INCREMENT PRIMARY KEY,
        name VARCHAR(120) NOT NULL,
        phone VARCHAR(10) NOT NULL UNIQUE,
        role VARCHAR(30) NOT NULL,
        password_hash VARCHAR(200) NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS fb_food (
        id INT AUTO_INCREMENT PRIMARY KEY,
        donor_id INT NOT NULL,
        name VARCHAR(200) NOT NULL,
        food_type VARCHAR(10) NOT NULL,
        suitable_for VARCHAR(10) NOT NULL,
        quantity INT NOT NULL,
        available INT NOT NULL,
        unit VARCHAR(20) NOT NULL,
        best_before DATETIME NOT NULL,
        area VARCHAR(100) NOT NULL,
        address VARCHAR(255) NOT NULL,
        can_deliver TINYINT NOT NULL DEFAULT 0,
        notes VARCHAR(500),
        is_open TINYINT NOT NULL DEFAULT 1,
        created_at DATETIME NOT NULL,
        FOREIGN KEY (donor_id) REFERENCES fb_users(id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS fb_requests (
        id INT AUTO_INCREMENT PRIMARY KEY,
        food_id INT NOT NULL,
        user_id INT NOT NULL,
        quantity INT NOT NULL,
        need_delivery TINYINT NOT NULL DEFAULT 0,
        message VARCHAR(500),
        pickup_code CHAR(4) NOT NULL,
        status VARCHAR(15) NOT NULL DEFAULT 'Pending',
        report VARCHAR(500),
        created_at DATETIME NOT NULL,
        FOREIGN KEY (food_id) REFERENCES fb_food(id),
        FOREIGN KEY (user_id) REFERENCES fb_users(id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
]


# ---------- database ----------
def connect():
    return pymysql.connect(**DB)


def query(sql, args=()):
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, args)
        return list(cur.fetchall())


def execute(sql, args=()):
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, args)
        conn.commit()
        return cur.lastrowid


@st.cache_resource(show_spinner=False)
def init_db():
    with connect() as conn, conn.cursor() as cur:
        for statement in SCHEMA:
            cur.execute(statement)
    return True


def now():
    """Indian time, even when the server clock is UTC (as in Colab)."""
    return datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None, second=0, microsecond=0)


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
    return f"{salt}${digest}"


def check_password(password, stored):
    return hmac.compare_digest(hash_password(password, stored.split("$")[0]), stored)


# ---------- actions ----------
def register(name, phone, role, password):
    try:
        execute("INSERT INTO fb_users (name, phone, role, password_hash) VALUES (%s,%s,%s,%s)",
                (name, phone, role, hash_password(password)))
        return True
    except pymysql.IntegrityError:
        return False


def login(phone, password):
    rows = query("SELECT * FROM fb_users WHERE phone=%s", (phone,))
    if rows and check_password(password, rows[0]["password_hash"]):
        return {k: rows[0][k] for k in ("id", "name", "phone", "role")}
    return None


def add_food(donor_id, name, food_type, suitable_for, quantity, unit, hours, area, address, can_deliver, notes):
    return execute(
        """INSERT INTO fb_food (donor_id, name, food_type, suitable_for, quantity, available, unit,
           best_before, area, address, can_deliver, notes, created_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (donor_id, name, food_type, suitable_for, quantity, quantity, unit,
         now() + timedelta(hours=hours), area, address, int(can_deliver), notes, now()))


def request_food(food_id, user_id, quantity, need_delivery, message):
    if query("SELECT id FROM fb_requests WHERE food_id=%s AND user_id=%s AND status IN ('Pending','Accepted')",
             (food_id, user_id)):
        return False, "You already have an open request for this food."
    execute("""INSERT INTO fb_requests (food_id, user_id, quantity, need_delivery, message, pickup_code, created_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (food_id, user_id, quantity, int(need_delivery), message, f"{secrets.randbelow(10000):04d}", now()))
    return True, "Request sent. Track it in My Requests."


def accept_request(request_id):
    """Reserve the quantity. Row locks stop the same food being promised twice."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM fb_requests WHERE id=%s FOR UPDATE", (request_id,))
        req = cur.fetchone()
        cur.execute("SELECT * FROM fb_food WHERE id=%s FOR UPDATE", (req["food_id"],))
        food = cur.fetchone()
        if req["status"] != "Pending":
            return False, "This request has already been handled."
        if not food["is_open"] or food["best_before"] <= now():
            return False, "This food is closed or past its best-before time."
        if req["quantity"] > food["available"]:
            return False, f"Only {food['available']} {food['unit']} left."
        cur.execute("UPDATE fb_food SET available=available-%s WHERE id=%s", (req["quantity"], food["id"]))
        cur.execute("UPDATE fb_requests SET status='Accepted' WHERE id=%s", (request_id,))
        conn.commit()
    return True, "Accepted. The food is reserved."


def set_status(request_id, old, new):
    execute("UPDATE fb_requests SET status=%s WHERE id=%s AND status=%s", (new, request_id, old))


def cancel_accepted(request_id):
    """Cancel an accepted request and put the food back."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM fb_requests WHERE id=%s FOR UPDATE", (request_id,))
        req = cur.fetchone()
        if req["status"] != "Accepted":
            return
        cur.execute("UPDATE fb_food SET available=available+%s WHERE id=%s", (req["quantity"], req["food_id"]))
        cur.execute("UPDATE fb_requests SET status='Cancelled' WHERE id=%s", (request_id,))
        conn.commit()


def collect(request_id, code):
    req = query("SELECT * FROM fb_requests WHERE id=%s", (request_id,))[0]
    if code.strip() != req["pickup_code"]:
        return False, "Wrong pickup code."
    set_status(request_id, "Accepted", "Collected")
    return True, "Collected. Thank you for saving food!"


def close_food(food_id):
    execute("UPDATE fb_food SET is_open=0 WHERE id=%s", (food_id,))
    execute("UPDATE fb_requests SET status='Declined' WHERE food_id=%s AND status='Pending'", (food_id,))


def load_demo():
    people = [("Annapoorna Hotel", "9000000001", DONOR), ("Hope Shelter", "9000000002", NEEDY),
              ("Street Paws", "9000000003", FEEDER)]
    for name, phone, role in people:
        register(name, phone, role, DEMO_PASSWORD)
    donor = query("SELECT id FROM fb_users WHERE phone='9000000001'")[0]["id"]
    if not query("SELECT id FROM fb_food WHERE donor_id=%s AND is_open=1 AND best_before>%s", (donor, now())):
        add_food(donor, "Veg meals", "Veg", "People", 40, "plates", 5, "Gandhipuram", "Near the bus stand", True,
                 "Packed in containers")
        add_food(donor, "Bread packets", "Veg", "Both", 20, "packets", 20, "Peelamedu", "Avinashi Road", False,
                 "Sealed")
        add_food(donor, "Plain rice and chicken pieces", "Non-veg", "Animals", 8, "kg", 6, "RS Puram", "DB Road",
                 False, "No spices added")


# ---------- screens ----------
def flash(ok, text):
    st.session_state.flash = (ok, text)
    st.rerun()


def e(value):
    return html.escape(str(value or ""))


def time_left(best_before):
    minutes = int((best_before - now()).total_seconds() // 60)
    colour = "red" if minutes <= 120 else "orange" if minutes <= 360 else "green"
    text = f"{minutes // 60} h {minutes % 60} min left" if minutes >= 60 else f"{max(minutes, 0)} min left"
    return f":{colour}-background[⏳ {text}]"


def food_title(food):
    dot = "🟢" if food["food_type"] == "Veg" else "🔴"
    st.markdown(f"<h4 style='padding:0'>{dot} {e(food['name'])}</h4>", unsafe_allow_html=True)


def page_home():
    st.markdown("""<div style="background:#14532d;color:white;padding:28px 32px;border-radius:18px">
        <h1 style="color:white;margin:0;padding:0">🍲 Food Bridge</h1>
        <p style="font-size:1.15rem;margin:8px 0 0">Don't waste food when someone is waiting for a meal.<br>
        Food Bridge connects surplus food with those who need it.</p></div>""", unsafe_allow_html=True)
    st.write("")
    goals = [("♻️ Reduce food wastage", "Share surplus food before it is thrown away."),
             ("🤝 Help needy people", "Make food available to underprivileged communities."),
             ("🐕 Support animal feeders", "Find suitable food for stray dogs and other animals.")]
    for col, (title, text) in zip(st.columns(3), goals):
        with col.container(border=True):
            st.markdown(f"**{title}**")
            st.write(text)
    st.subheader("Impact so far")
    s = query("""SELECT COUNT(*) pickups, COUNT(DISTINCT user_id) receivers FROM fb_requests
                 WHERE status='Collected'""")[0]
    live = query("SELECT COUNT(*) n FROM fb_food WHERE is_open=1 AND available>0 AND best_before>%s", (now(),))[0]["n"]
    donors = query("SELECT COUNT(DISTINCT donor_id) n FROM fb_food")[0]["n"]
    for col, (label, value) in zip(st.columns(4), [("Food available now", live), ("Successful pickups", s["pickups"]),
                                                   ("Donors", donors), ("People and feeders served", s["receivers"])]):
        col.metric(label, value, border=True)
    rows = query("""SELECT f.unit, SUM(r.quantity) total FROM fb_requests r JOIN fb_food f ON f.id=r.food_id
                    WHERE r.status='Collected' GROUP BY f.unit""")
    if rows:
        st.caption("Food saved: " + " · ".join(f"{int(r['total'])} {r['unit']}" for r in rows))
    top = query("""SELECT u.name AS Donor, COUNT(*) AS Pickups FROM fb_requests r
                   JOIN fb_food f ON f.id=r.food_id JOIN fb_users u ON u.id=f.donor_id
                   WHERE r.status='Collected' GROUP BY u.id, u.name ORDER BY Pickups DESC LIMIT 5""")
    if top:
        st.subheader("🏆 Top donors")
        st.dataframe(pd.DataFrame(top), hide_index=True)


def page_account():
    st.header("🔐 Sign in")
    sign_in, create = st.tabs(["Sign in", "Create account"])
    with sign_in:
        with st.form("login"):
            phone = st.text_input("Phone number")
            password = st.text_input("Password", type="password")
            if st.form_submit_button("Sign in", type="primary"):
                user = login(phone.strip(), password)
                if user:
                    st.session_state.user = user
                    flash(True, f"Welcome, {user['name']}!")
                st.error("Wrong phone number or password.")
    with create:
        with st.form("register"):
            name = st.text_input("Name / Organisation").strip()
            phone = st.text_input("Phone number (10 digits)").strip()
            role = st.selectbox("I am a", ROLES)
            password = st.text_input("Password (6 or more characters)", type="password")
            if st.form_submit_button("Create account", type="primary"):
                if not name or not (phone.isdigit() and len(phone) == 10) or len(password) < 6:
                    st.error("Enter a name, a 10-digit phone number and a password of 6 or more characters.")
                elif register(name, phone, role, password):
                    st.session_state.user = login(phone, password)
                    flash(True, "Account created.")
                else:
                    st.error("That phone number is already registered.")


def page_donate(user):
    st.header("🎁 Donate surplus food")
    with st.form("donate", clear_on_submit=False):
        name = st.text_input("Food name *", placeholder="e.g. Vegetable rice").strip()
        c1, c2, c3 = st.columns(3)
        quantity = c1.number_input("Quantity *", 1, 5000, 10)
        unit = c2.selectbox("Unit", ["plates", "kg", "packets", "litres"])
        hours = c3.number_input("Safe to eat for (hours) *", 1, 72, 4)
        c1, c2 = st.columns(2)
        food_type = c1.radio("Type", ["Veg", "Non-veg"], horizontal=True)
        suitable = c2.radio("Suitable for", list(FOR_LABEL), format_func=FOR_LABEL.get, horizontal=True)
        area = st.text_input("Area *", placeholder="e.g. Gandhipuram").strip()
        address = st.text_input("Pickup address *").strip()
        can_deliver = st.checkbox("I can deliver the food")
        notes = st.text_area("Notes (packing, allergens, instructions)", max_chars=500)
        safe = st.checkbox("✅ I confirm this food is fresh, hygienically stored and not spoiled.")
        if st.form_submit_button("📢 Post food", type="primary"):
            if not (name and area and address and safe):
                st.error("Fill all fields marked * and confirm the food safety box.")
            else:
                add_food(user["id"], name, food_type, suitable, quantity, unit, hours, area, address,
                         can_deliver, notes.strip())
                flash(True, f"{name} is now listed.")


def page_find(user):
    st.header("🔎 Available food")
    c1, c2 = st.columns(2)
    search = c1.text_input("Search food").strip()
    area = c2.text_input("Filter by area").strip()
    allowed = ("Animals", "Both") if user["role"] == FEEDER else ("People", "Both")
    foods = query("""SELECT f.*, u.name AS donor FROM fb_food f JOIN fb_users u ON u.id=f.donor_id
                     WHERE f.is_open=1 AND f.available>0 AND f.best_before>%s AND f.suitable_for IN (%s,%s)
                     AND f.name LIKE %s AND f.area LIKE %s ORDER BY f.best_before""",
                  (now(), *allowed, f"%{search}%", f"%{area}%"))
    if not foods:
        st.info("No food is available right now. Please check again soon.")
    for food in foods:
        with st.container(border=True):
            food_title(food)
            st.markdown(f"{time_left(food['best_before'])}  **{food['available']} {food['unit']}** available · "
                        f"{FOR_LABEL[food['suitable_for']]}")
            st.text(f"📍 {food['area']} · by {food['donor']}" + (" · delivery possible" if food["can_deliver"] else ""))
            if food["notes"]:
                st.text(f"📝 {food['notes']}")
            with st.expander("🙋 Request this food"):
                with st.form(f"req{food['id']}"):
                    qty = st.number_input("Quantity needed", 1, food["available"], min(5, food["available"]))
                    delivery = food["can_deliver"] and st.checkbox("I need delivery")
                    message = st.text_input("Message to donor", max_chars=500)
                    if st.form_submit_button("Send request", type="primary"):
                        flash(*request_food(food["id"], user["id"], qty, delivery, message.strip()))


def page_my_food(user):
    st.header("📋 My food and requests")
    foods = query("SELECT * FROM fb_food WHERE donor_id=%s ORDER BY created_at DESC, id DESC", (user["id"],))
    if not foods:
        st.info("You have not posted any food yet.")
    for food in foods:
        live = food["is_open"] and food["best_before"] > now()
        with st.container(border=True):
            food_title(food)
            status = time_left(food["best_before"]) if live else ":gray-background[Closed / expired]"
            st.markdown(f"{status}  {food['available']} of {food['quantity']} {food['unit']} not yet reserved")
            reqs = query("""SELECT r.*, u.name, u.phone, u.role FROM fb_requests r JOIN fb_users u ON u.id=r.user_id
                            WHERE r.food_id=%s ORDER BY r.id""", (food["id"],))
            for r in reqs:
                st.divider()
                st.text(f"{ICON[r['role']]} {r['name']} · 📞 {r['phone']} · {r['quantity']} {food['unit']}"
                        + (" · needs delivery" if r["need_delivery"] else "") + f" · {r['status']}")
                if r["message"]:
                    st.text(f"💬 {r['message']}")
                if r["report"]:
                    st.error("Problem reported by the receiver:")
                    st.text(r["report"])
                if r["status"] == "Pending":
                    c1, c2 = st.columns(2)
                    if c1.button("✅ Accept", key=f"a{r['id']}", disabled=not live):
                        flash(*accept_request(r["id"]))
                    if c2.button("✕ Decline", key=f"d{r['id']}"):
                        set_status(r["id"], "Pending", "Declined")
                        flash(True, "Request declined.")
                elif r["status"] == "Accepted":
                    code = st.text_input("Ask the receiver for the 4-digit pickup code", key=f"c{r['id']}")
                    c1, c2 = st.columns(2)
                    if c1.button("📦 Confirm pickup", key=f"p{r['id']}"):
                        flash(*collect(r["id"], code))
                    if c2.button("Did not come", key=f"n{r['id']}"):
                        cancel_accepted(r["id"])
                        flash(True, "Cancelled. The food is available again.")
            if live and st.button("Close this listing", key=f"x{food['id']}"):
                close_food(food["id"])
                flash(True, "Listing closed.")


def page_my_requests(user):
    st.header("🧾 My requests")
    reqs = query("""SELECT r.*, f.name AS food, f.unit, f.area, f.address, f.best_before, f.is_open,
                    u.name AS donor, u.phone AS donor_phone FROM fb_requests r
                    JOIN fb_food f ON f.id=r.food_id JOIN fb_users u ON u.id=f.donor_id
                    WHERE r.user_id=%s ORDER BY r.id DESC""", (user["id"],))
    if not reqs:
        st.info("You have not requested any food yet.")
    for r in reqs:
        status = r["status"]
        if status == "Pending" and (not r["is_open"] or r["best_before"] <= now()):
            status = "Expired"
        with st.container(border=True):
            st.text(f"{r['food']} · {r['quantity']} {r['unit']} · {status}")
            if status == "Accepted":
                st.success(f"Your pickup code: **{r['pickup_code']}** (tell it to the donor when you get the food)")
                st.text(f"📍 {r['address']}, {r['area']}\n👤 {r['donor']} · 📞 {r['donor_phone']}\n"
                        f"🕒 Collect before {r['best_before']:%d %b, %I:%M %p}")
                st.link_button("🗺️ Open in Google Maps", "https://www.google.com/maps/search/?api=1&query="
                               + quote_plus(f"{r['address']}, {r['area']}"))
                if st.button("Cancel pickup", key=f"cx{r['id']}"):
                    cancel_accepted(r["id"])
                    flash(True, "Pickup cancelled.")
            elif status == "Pending":
                if st.button("Cancel request", key=f"cp{r['id']}"):
                    set_status(r["id"], "Pending", "Cancelled")
                    flash(True, "Request cancelled.")
            elif status == "Collected":
                with st.expander("⚠️ Report a problem (spoiled or unsafe food)"):
                    text = st.text_input("What was wrong?", key=f"rt{r['id']}", max_chars=500)
                    if st.button("Send report", key=f"rb{r['id']}") and text.strip():
                        execute("UPDATE fb_requests SET report=%s WHERE id=%s", (text.strip(), r["id"]))
                        flash(True, "Report sent to the donor.")


def main():
    st.set_page_config(page_title="Food Bridge", page_icon="🍲", layout="centered")
    try:
        init_db()
    except pymysql.MySQLError as error:
        st.error(f"Cannot connect to MySQL: {error}")
        st.info("Start MySQL and check the database name, user and password.")
        st.stop()

    user = st.session_state.get("user")
    pages = {"🏠 Home": page_home}
    if not user:
        pages["🔐 Sign in"] = page_account
    elif user["role"] == DONOR:
        pages["🎁 Donate food"] = lambda: page_donate(user)
        pages["📋 My food and requests"] = lambda: page_my_food(user)
    else:
        pages["🔎 Find food"] = lambda: page_find(user)
        pages["🧾 My requests"] = lambda: page_my_requests(user)

    with st.sidebar:
        st.title("🍲 Food Bridge")
        if user:
            st.text(f"{ICON[user['role']]} {user['name']}\n{user['role']}")
        choice = st.radio("Menu", list(pages), label_visibility="collapsed")
        if user and st.button("Sign out"):
            del st.session_state["user"]
            st.rerun()
        st.divider()
        if st.button("➕ Load demo data"):
            load_demo()
            flash(True, f"Demo ready. Phones 9000000001 (donor), 9000000002 (NGO), 9000000003 (feeder). "
                        f"Password: {DEMO_PASSWORD}")
        st.caption("🛡️ Always check food before eating or feeding it.")

    if "flash" in st.session_state:
        ok, text = st.session_state.pop("flash")
        (st.success if ok else st.error)(text)
    pages[choice]()


if __name__ == "__main__":
    main()
