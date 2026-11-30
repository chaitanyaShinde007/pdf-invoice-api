import os
import random
import secrets
import sqlite3
from datetime import datetime
from typing import List, Literal, Optional
from fastapi import FastAPI, HTTPException, Header, Response, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from passlib.context import CryptContext
from pydantic import BaseModel, EmailStr, Field
from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

app = FastAPI(
    title="Automated PDF Invoice & Receipt Generator API",
    version="2.1.0",
    description="Multi-tenant SaaS & REST API with Admin Dashboard."
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
env = Environment(loader=FileSystemLoader(os.path.join(BASE_DIR, "templates")))
OUTPUT_DIR = os.path.join(BASE_DIR, "generated_pdfs")
DB_PATH = os.path.join(BASE_DIR, "users.db")
os.makedirs(OUTPUT_DIR, exist_ok=True)

# Set your Admin Email via Render Environment Variable (or edit the fallback below)
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@example.com").strip().lower()
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


# --- SQLite Database Setup ---
def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            api_key TEXT UNIQUE NOT NULL,
            pdf_count INTEGER DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()


init_db()


def get_user_by_api_key(api_key: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute(
        "SELECT id, company_name, email, api_key, pdf_count FROM users WHERE api_key = ?",
        (api_key,)
    )
    row = cur.fetchone()
    conn.close()
    return row


# --- Pydantic Models ---
class Party(BaseModel):
    name: str = Field(..., min_length=1)
    address: Optional[str] = ""
    email: EmailStr
    tax_id: Optional[str] = None


class LineItem(BaseModel):
    description: str = Field(..., min_length=1)
    quantity: float = Field(..., gt=0)
    unit_price: float = Field(..., ge=0)


class DocumentRequest(BaseModel):
    doc_type: Literal["invoice", "receipt"]
    document_number: Optional[str] = None
    date: str = Field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d"))
    payment_status: Optional[str] = "Unpaid"
    currency: str = "₹"
    tax_rate: float = Field(18.0, ge=0, le=100)
    sender: Party
    customer: Party
    items: List[LineItem] = Field(..., min_length=1)
    notes: Optional[str] = None


# --- Auth Routes ---
@app.get("/login", response_class=HTMLResponse)
def login_page():
    return env.get_template("login.html").render(error=None, success=None)


@app.post("/register", response_class=HTMLResponse)
def register_user(
    company_name: str = Form(...),
    email: str = Form(...),
    password: str = Form(...)
):
    hashed_pw = pwd_context.hash(password)
    new_api_key = f"sk_live_{secrets.token_hex(16)}"

    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            "INSERT INTO users (company_name, email, password_hash, api_key, pdf_count) VALUES (?, ?, ?, ?, 0)",
            (company_name.strip(), email.strip().lower(), hashed_pw, new_api_key)
        )
        conn.commit()
        conn.close()
    except sqlite3.IntegrityError:
        return env.get_template("login.html").render(
            error="An account with this email already exists. Please sign in.",
            success=None
        )

    response = RedirectResponse(url="/", status_code=303)
    response.set_cookie(key="user_api_key", value=new_api_key, httponly=True, samesite="lax")
    return response


@app.post("/login")
def login_submit(email: str = Form(...), password: str = Form(...)):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute(
        "SELECT password_hash, api_key FROM users WHERE email = ?",
        (email.strip().lower(),)
    )
    row = cur.fetchone()
    conn.close()

    if row and pwd_context.verify(password, row):
        response = RedirectResponse(url="/", status_code=303)
        response.set_cookie(key="user_api_key", value=row, httponly=True, samesite="lax")
        return response

    html_error = env.get_template("login.html").render(
        error="Invalid email or password.",
        success=None
    )
    return HTMLResponse(content=html_error, status_code=401)


@app.get("/logout")
def logout():
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("user_api_key")
    return response


# --- Protected Web UI ---
@app.get("/", response_class=HTMLResponse)
def serve_ui(request: Request):
    session_key = request.cookies.get("user_api_key")
    if not session_key:
        return RedirectResponse(url="/login", status_code=303)

    user = get_user_by_api_key(session_key)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    return env.get_template("ui.html").render(
        company_name=user,
        api_key=user,
        is_admin=(user == ADMIN_EMAIL)
    )


# --- Admin Dashboard Routes ---
@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard(request: Request):
    session_key = request.cookies.get("user_api_key")
    user = get_user_by_api_key(session_key) if session_key else None

    if not user or user != ADMIN_EMAIL:
        raise HTTPException(status_code=403, detail="Admin access required.")

    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute("SELECT id, company_name, email, api_key, pdf_count FROM users ORDER BY id DESC")
    rows = cur.fetchall()
    conn.close()

    users_list = [
        {"id": r, "company_name": r, "email": r, "api_key": r, "pdf_count": r}
        for r in rows
    ]
    total_pdfs = sum(u["pdf_count"] for u in users_list)

    return env.get_template("admin.html").render(
        users=users_list,
        total_users=len(users_list),
        total_pdfs=total_pdfs,
        admin_email=ADMIN_EMAIL
    )


@app.post("/admin/delete/{user_id}")
def delete_user(user_id: int, request: Request):
    session_key = request.cookies.get("user_api_key")
    user = get_user_by_api_key(session_key) if session_key else None

    if not user or user != ADMIN_EMAIL:
        raise HTTPException(status_code=403, detail="Admin access required.")

    conn = sqlite3.connect(DB_PATH)
    conn.execute("DELETE FROM users WHERE id = ? AND email != ?", (user_id, ADMIN_EMAIL))
    conn.commit()
    conn.close()

    return RedirectResponse(url="/admin", status_code=303)


# --- Multi-Tenant PDF Generation API ---
@app.post("/api/v1/generate-pdf")
def generate_pdf(
    payload: DocumentRequest,
    x_api_key: str = Header(..., description="Your Company API Key")
):
    user = get_user_by_api_key(x_api_key)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or unregistered API Key")

    if not payload.document_number or not payload.document_number.strip():
        prefix = "INV" if payload.doc_type == "invoice" else "REC"
        date_stamp = datetime.now().strftime("%Y%m%d")
        random_code = random.randint(1000, 9999)
        doc_num = f"{prefix}-{date_stamp}-{random_code}"
    else:
        doc_num = payload.document_number.strip()

    subtotal = 0.0
    processed_items = []

    for item in payload.items:
        line_total = round(item.quantity * item.unit_price, 2)
        subtotal += line_total
        processed_items.append({
            "description": item.description,
            "quantity": item.quantity,
            "unit_price": item.unit_price,
            "total": line_total
        })

    subtotal = round(subtotal, 2)
    tax_amount = round(subtotal * (payload.tax_rate / 100), 2)
    grand_total = round(subtotal + tax_amount, 2)

    rendered_html = env.get_template("document.html").render(
        doc_type=payload.doc_type,
        document_number=doc_num,
        date=payload.date,
        payment_status="Paid" if payload.doc_type == "receipt" else payload.payment_status,
        currency=payload.currency,
        tax_rate=payload.tax_rate,
        sender=payload.sender,
        customer=payload.customer,
        items=processed_items,
        subtotal=subtotal,
        tax_amount=tax_amount,
        grand_total=grand_total,
        notes=payload.notes
    )

    pdf_bytes = HTML(string=rendered_html).write_pdf()
    filename = f"{payload.doc_type}-{doc_num}.pdf"
    with open(os.path.join(OUTPUT_DIR, filename), "wb") as f:
        f.write(pdf_bytes)

    # Increment user's generated PDF counter
    conn = sqlite3.connect(DB_PATH)
    conn.execute("UPDATE users SET pdf_count = pdf_count + 1 WHERE id = ?", (user,))
    conn.commit()
    conn.close()

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )
