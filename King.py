import streamlit as st
import sqlite3
import pandas as pd
import smtplib
import time
import uuid
import requests
import imaplib
import email
from datetime import date, datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

DB = "cold_email.db"
DAILY_LIMIT = 30

# ================= PAGE CONFIG =================
st.set_page_config(
    page_title="Cold Email System",
    page_icon="📧",
    layout="wide",
    initial_sidebar_state="expanded"
)

# ================= STATE =================
if "running" not in st.session_state:
    st.session_state.running = False
if "tg_token" not in st.session_state:
    st.session_state.tg_token = ""
if "tg_chat" not in st.session_state:
    st.session_state.tg_chat = ""

log_box = st.empty()

def log(msg):
    """Display log message with timestamp"""
    timestamp = datetime.now().strftime("%H:%M:%S")
    log_box.write(f"[{timestamp}] {msg}")

# ================= DB =================
def db():
    """Create database connection"""
    return sqlite3.connect(DB, check_same_thread=False)

def init_db():
    """Initialize all database tables"""
    conn = db()
    cur = conn.cursor()

    # Campaigns table
    cur.execute("""CREATE TABLE IF NOT EXISTS campaigns(
        name TEXT PRIMARY KEY,
        created_date TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    # Leads table
    cur.execute("""CREATE TABLE IF NOT EXISTS leads(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT NOT NULL,
        icebreaker TEXT,
        campaign TEXT NOT NULL,
        tracking_id TEXT UNIQUE,
        replied INTEGER DEFAULT 0,
        step INTEGER DEFAULT 0,
        created_date TEXT DEFAULT CURRENT_TIMESTAMP,
        last_sent TEXT
    )""")

    # Inboxes table
    cur.execute("""CREATE TABLE IF NOT EXISTS inboxes(
        email TEXT PRIMARY KEY,
        password TEXT NOT NULL,
        added_date TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    # Templates table
    cur.execute("""CREATE TABLE IF NOT EXISTS templates(
        step INTEGER PRIMARY KEY,
        subject TEXT NOT NULL,
        body TEXT NOT NULL,
        updated_date TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    # Campaign inboxes mapping
    cur.execute("""CREATE TABLE IF NOT EXISTS campaign_inboxes(
        campaign TEXT NOT NULL,
        email TEXT NOT NULL,
        PRIMARY KEY(campaign, email),
        FOREIGN KEY(campaign) REFERENCES campaigns(name),
        FOREIGN KEY(email) REFERENCES inboxes(email)
    )""")

    # Send log for daily limits
    cur.execute("""CREATE TABLE IF NOT EXISTS send_log(
        email TEXT NOT NULL,
        date TEXT NOT NULL,
        count INTEGER DEFAULT 0,
        PRIMARY KEY(email, date)
    )""")

    # Settings table
    cur.execute("""CREATE TABLE IF NOT EXISTS settings(
        key TEXT PRIMARY KEY,
        value TEXT
    )""")

    conn.commit()
    conn.close()

init_db()

# ================= SETTINGS =================
def save_setting(key, value):
    """Save setting to database"""
    conn = db()
    conn.execute("REPLACE INTO settings VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()

def get_setting(key):
    """Get setting from database"""
    conn = db()
    result = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return result[0] if result else ""

# ================= TELEGRAM =================
def notify(msg):
    """Send Telegram notification"""
    try:
        token = st.session_state.get("tg_token", "") or get_setting("tg_token")
        chat = st.session_state.get("tg_chat", "") or get_setting("tg_chat")

        if not token or not chat:
            return False

        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={"chat_id": chat, "text": msg},
            timeout=5
        )
        return response.status_code == 200
    except Exception as e:
        log(f"Telegram error: {e}")
        return False

# ================= DAILY LIMIT CHECK =================
def can_send_today(inbox_email):
    """Check if inbox can send more emails today"""
    conn = db()
    today = str(date.today())
    
    result = conn.execute(
        "SELECT count FROM send_log WHERE email=? AND date=?",
        (inbox_email, today)
    ).fetchone()
    conn.close()
    
    count = result[0] if result else 0
    return count < DAILY_LIMIT

def increment_send_count(inbox_email):
    """Increment send count for today"""
    conn = db()
    today = str(date.today())
    
    conn.execute("""
        INSERT INTO send_log (email, date, count) VALUES (?, ?, 1)
        ON CONFLICT(email, date) DO UPDATE SET count=count+1
    """, (inbox_email, today))
    conn.commit()
    conn.close()

def get_send_count(inbox_email):
    """Get send count for today"""
    conn = db()
    today = str(date.today())
    
    result = conn.execute(
        "SELECT count FROM send_log WHERE email=? AND date=?",
        (inbox_email, today)
    ).fetchone()
    conn.close()
    
    return result[0] if result else 0

# ================= SAFE CSV HANDLER =================
def clean_csv(df):
    """Clean and validate CSV data"""
    try:
        # Normalize column names
        df.columns = df.columns.str.lower().str.strip()

        # Check required columns
        required = ["name", "email", "icebreaker"]
        missing = [c for c in required if c not in df.columns]

        if missing:
            st.error(f"❌ Missing columns in CSV: {', '.join(missing)}")
            st.info(f"✅ Required columns: {', '.join(required)}")
            return None

        # Keep only required columns
        df = df[required].copy()
        
        # Remove empty rows
        df = df.dropna(subset=["email"])
        
        # Remove duplicate emails
        df = df.drop_duplicates(subset=["email"])
        
        # Validate email format
        df = df[df["email"].str.contains("@", na=False)]

        if len(df) == 0:
            st.error("❌ No valid data found in CSV")
            return None

        return df

    except Exception as e:
        st.error(f"❌ CSV Error: {e}")
        return None

# ================= EMAIL SENDING =================
def send_email(acc, lead, subject, body):
    """Send email with proper error handling"""
    try:
        # Replace placeholders
        body = body.replace("{name}", str(lead.get("name", "")).strip())
        body = body.replace("{icebreaker}", str(lead.get("icebreaker", "")).strip())
        body += f"\n\nref:{lead.get('tracking_id', '')}"

        # Create message
        msg = MIMEMultipart()
        msg["Subject"] = subject
        msg["From"] = acc["email"]
        msg["To"] = lead["email"]
        msg.attach(MIMEText(body, "plain"))

        # Send via Outlook
        server = smtplib.SMTP("smtp-mail.outlook.com", 587, timeout=30)
        server.starttls()
        server.login(acc["email"], acc["password"])
        server.send_message(msg)
        server.quit()

        return True

    except smtplib.SMTPAuthenticationError:
        log(f"❌ Auth failed for {acc['email']} - check password")
        return False
    except smtplib.SMTPException as e:
        log(f"❌ SMTP error: {e}")
        return False
    except Exception as e:
        log(f"❌ Send error: {e}")
        return False

# ================= REPLY DETECTION =================
def check_replies():
    """Check for replies in all inboxes"""
    try:
        conn = db()
        cur = conn.cursor()

        inboxes = cur.execute("SELECT email, password FROM inboxes").fetchall()
        
        keywords = ["thanks", "thank you", "interested", "yes", "sure", "later", "not interested"]

        for inbox_email, inbox_password in inboxes:
            try:
                # Connect to Outlook IMAP
                mail = imaplib.IMAP4_SSL("imap-mail.outlook.com", timeout=10)
                mail.login(inbox_email, inbox_password)
                mail.select("INBOX")

                # Get unread emails
                _, msgs = mail.search(None, "UNSEEN")

                if not msgs[0]:
                    mail.logout()
                    continue

                for msg_id in msgs[0].split():
                    try:
                        _, data = mail.fetch(msg_id, "RFC822")
                        msg = email.message_from_bytes(data[0][1])

                        sender = str(msg.get("From", "")).lower()
                        subject = str(msg.get("Subject", "")).lower()
                        
                        # Extract body
                        body = ""
                        if msg.is_multipart():
                            for part in msg.walk():
                                if part.get_content_type() == "text/plain":
                                    try:
                                        body += part.get_payload(decode=True).decode(errors="ignore")
                                    except:
                                        pass
                        else:
                            try:
                                body = msg.get_payload(decode=True).decode(errors="ignore")
                            except:
                                pass

                        full_text = (subject + " " + body).lower()

                        # Check all leads for reply
                        leads = cur.execute(
                            "SELECT id, email, tracking_id FROM leads WHERE replied=0"
                        ).fetchall()

                        for lead_id, lead_email, tracking_id in leads:
                            # Match conditions
                            email_match = lead_email.lower() in sender
                            tracking_match = tracking_id in full_text if tracking_id else False
                            reply_match = "re:" in subject and any(k in full_text for k in keywords)

                            if email_match or tracking_match or reply_match:
                                cur.execute("UPDATE leads SET replied=1 WHERE id=?", (lead_id,))
                                notify(f"🔥 Reply from {lead_email}")

                    except Exception as e:
                        continue

                mail.logout()

            except Exception as e:
                log(f"⚠️ Error checking {inbox_email}: {e}")
                continue

        conn.commit()
        conn.close()

    except Exception as e:
        log(f"❌ Reply check failed: {e}")

# ================= RUN ENGINE =================
def run_campaign(campaign, step):
    """Run email campaign for specific step"""
    if st.session_state.running:
        st.warning("⚠️ Campaign already running")
        return

    st.session_state.running = True

    try:
        log(f"🚀 Starting campaign: {campaign} (Step {step})")
        check_replies()

        conn = db()
        cur = conn.cursor()

        # Get inboxes
        inboxes = cur.execute("SELECT email, password FROM inboxes").fetchall()

        # Get template
        template = cur.execute(
            "SELECT subject, body FROM templates WHERE step=?",
            (step,)
        ).fetchone()

        # Get leads
        leads = cur.execute("""
            SELECT id, name, email, icebreaker, campaign, tracking_id, step
            FROM leads
            WHERE campaign=? AND replied=0 AND step=?
        """, (campaign, step)).fetchall()

        conn.close()

        if not inboxes:
            st.error("❌ No inboxes configured")
            return

        if not template:
            st.error("❌ No template found for this step")
            return

        if not leads:
            st.info("✅ No new leads to send")
            return

        inbox_index = 0
        sent, failed, skipped = 0, 0, 0

        for lead in leads:
            lead_data = {
                "id": lead[0],
                "name": lead[1],
                "email": lead[2],
                "icebreaker": lead[3],
                "campaign": lead[4],
                "tracking_id": lead[5],
                "step": lead[6]
            }

            # Get inbox
            inbox_email, inbox_password = inboxes[inbox_index]

            # Check daily limit
            if not can_send_today(inbox_email):
                skipped += 1
                log(f"⏸️ {inbox_email} reached daily limit ({DAILY_LIMIT})")
                inbox_index = (inbox_index + 1) % len(inboxes)
                continue

            # Send email
            if send_email(
                {"email": inbox_email, "password": inbox_password},
                lead_data,
                template[0],
                template[1]
            ):
                sent += 1
                increment_send_count(inbox_email)
                
                # Update lead
                conn = db()
                conn.execute(
                    "UPDATE leads SET step=step+1, last_sent=? WHERE id=?",
                    (datetime.now().isoformat(), lead_data["id"])
                )
                conn.commit()
                conn.close()

                log(f"✅ Sent to {lead_data['email']}")
            else:
                failed += 1
                log(f"❌ Failed to send to {lead_data['email']}")

            # Rotate inbox
            inbox_index = (inbox_index + 1) % len(inboxes)
            
            # Delay
            time.sleep(2)

        # Summary
        summary = f"📊 Campaign Complete - Sent: {sent} | Failed: {failed} | Skipped: {skipped}"
        log(summary)
        notify(summary)
        st.success(summary)

    except Exception as e:
        st.error(f"❌ Campaign error: {e}")
        log(f"❌ {e}")
    finally:
        st.session_state.running = False

# ================= UI =================
st.title("📧 Cold Email System (Stable Build)")
st.markdown("---")

menu = st.sidebar.radio("📌 Menu", [
    "📊 Dashboard",
    "🎯 Campaigns",
    "📬 Inbox",
    "👥 Upload Leads",
    "📝 Templates",
    "🚀 Run Campaign",
    "🤖 Telegram",
    "⚙️ Settings"
])

# ================= DASHBOARD =================
if menu == "📊 Dashboard":
    col1, col2, col3 = st.columns(3)
    
    conn = db()
    total_leads = pd.read_sql("SELECT COUNT(*) as count FROM leads", conn)["count"][0]
    total_replies = pd.read_sql("SELECT COUNT(*) as count FROM leads WHERE replied=1", conn)["count"][0]
    total_campaigns = pd.read_sql("SELECT COUNT(*) as count FROM campaigns", conn)["count"][0]
    conn.close()
    
    with col1:
        st.metric("Total Leads", total_leads)
    with col2:
        st.metric("Replies", total_replies)
    with col3:
        st.metric("Campaigns", total_campaigns)
    
    st.subheader("Recent Leads")
    conn = db()
    df = pd.read_sql("""
        SELECT name, email, campaign, replied, last_sent 
        FROM leads 
        ORDER BY created_date DESC LIMIT 10
    """, conn)
    conn.close()
    st.dataframe(df, use_container_width=True)

# ================= CAMPAIGNS =================
elif menu == "🎯 Campaigns":
    st.subheader("Create Campaign")
    
    col1, col2 = st.columns([3, 1])
    
    with col1:
        name = st.text_input("Campaign Name", placeholder="e.g., Tech Startup Outreach")
    
    with col2:
        if st.button("➕ Create", use_container_width=True):
            if name.strip():
                conn = db()
                try:
                    conn.execute("INSERT INTO campaigns VALUES (?, ?)", (name, datetime.now().isoformat()))
                    conn.commit()
                    st.success(f"✅ Campaign '{name}' created")
                except sqlite3.IntegrityError:
                    st.error(f"❌ Campaign '{name}' already exists")
                finally:
                    conn.close()
            else:
                st.error("❌ Please enter a campaign name")
    
    st.subheader("All Campaigns")
    conn = db()
    campaigns = pd.read_sql("SELECT name, created_date FROM campaigns", conn)
    conn.close()
    
    if len(campaigns) > 0:
        st.dataframe(campaigns, use_container_width=True)
    else:
        st.info("No campaigns yet. Create one above!")

# ================= INBOX =================
elif menu == "📬 Inbox":
    st.subheader("Add Email Account")
    
    col1, col2 = st.columns(2)
    
    with col1:
        email_addr = st.text_input("Email Address", placeholder="your.email@outlook.com")
    
    with col2:
        password = st.text_input("App Password", type="password", placeholder="Enter app password (not regular password)")
    
    if st.button("➕ Add Email", use_container_width=True):
        if email_addr and password:
            if "@" not in email_addr:
                st.error("❌ Invalid email address")
            else:
                conn = db()
                try:
                    conn.execute("INSERT OR REPLACE INTO inboxes VALUES (?, ?, ?)", 
                                (email_addr, password, datetime.now().isoformat()))
                    conn.commit()
                    st.success(f"✅ Email '{email_addr}' added")
                except Exception as e:
                    st.error(f"❌ Error: {e}")
                finally:
                    conn.close()
        else:
            st.error("❌ Please fill all fields")
    
    st.subheader("Configured Emails")
    conn = db()
    inboxes = pd.read_sql("SELECT email, added_date FROM inboxes", conn)
    conn.close()
    
    if len(inboxes) > 0:
        st.dataframe(inboxes, use_container_width=True)
    else:
        st.info("No emails configured yet.")
    
    st.info("💡 Tip: Use Outlook app passwords, not your regular password")

# ================= UPLOAD LEADS =================
elif menu == "👥 Upload Leads":
    st.subheader("Import Leads from CSV")
    
    conn = db()
    campaigns = pd.read_sql("SELECT name FROM campaigns", conn)
    conn.close()

    if len(campaigns) == 0:
        st.warning("⚠️ Create a campaign first!")
    else:
        campaign = st.selectbox("Select Campaign", campaigns["name"].tolist())
        
        st.markdown("**CSV Format Required:**")
        st.code("name,email,icebreaker\nJohn Doe,john@example.com,Great article on AI!", language="csv")
        
        uploaded_file = st.file_uploader("Upload CSV File", type=["csv"])

        if uploaded_file:
            df = pd.read_csv(uploaded_file)
            df = clean_csv(df)

            if df is not None:
                st.subheader(f"Preview ({len(df)} leads)")
                st.dataframe(df, use_container_width=True)

                if st.button("✅ Import Leads", use_container_width=True):
                    conn = db()
                    try:
                        for _, row in df.iterrows():
                            conn.execute("""
                                INSERT INTO leads(name, email, icebreaker, campaign, tracking_id, created_date)
                                VALUES (?, ?, ?, ?, ?, ?)
                            """, (
                                row["name"].strip(),
                                row["email"].strip(),
                                row["icebreaker"].strip(),
                                campaign,
                                str(uuid.uuid4()),
                                datetime.now().isoformat()
                            ))
                        
                        conn.commit()
                        st.success(f"✅ {len(df)} leads imported successfully!")
                    except Exception as e:
                        st.error(f"❌ Import error: {e}")
                    finally:
                        conn.close()

# ================= TEMPLATES =================
elif menu == "📝 Templates":
    st.subheader("Email Templates")
    
    step = st.selectbox("Select Step", [0, 1, 2, 3])
    
    subject = st.text_input("Subject", placeholder="Your email subject here")
    body = st.text_area("Body", placeholder="Use {name} and {icebreaker} as placeholders", height=200)

    if