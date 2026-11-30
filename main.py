import os
import random
from datetime import datetime
from typing import List, Literal, Optional
from fastapi import FastAPI, HTTPException, Header, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, EmailStr, Field
from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

app = FastAPI(
    title="Automated PDF Invoice & Receipt Generator API",
    version="1.0.0",
    description="Generates print-ready PDF invoices and receipts from JSON payloads."
)

# Setup Jinja2 template loader and output folder
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
env = Environment(loader=FileSystemLoader(os.path.join(BASE_DIR, "templates")))
OUTPUT_DIR = os.path.join(BASE_DIR, "generated_pdfs")
os.makedirs(OUTPUT_DIR, exist_ok=True)

# API Key from Render Environment Variable (with local fallback)
API_KEY = os.getenv("API_KEY", "my-secret-api-key-123")


# --- Pydantic Data Models ---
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


# --- Web UI Route ---
@app.get("/", response_class=HTMLResponse)
def serve_ui():
    template = env.get_template("ui.html")
    return template.render(api_key=API_KEY)


# --- PDF Generation API Endpoint ---
@app.post("/api/v1/generate-pdf")
def generate_pdf(
    payload: DocumentRequest,
    x_api_key: str = Header(..., description="API Key")
):
    # 1. Verify API Key
    if x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid API Key")

    # 2. Auto-generate document number if blank
    if not payload.document_number or not payload.document_number.strip():
        prefix = "INV" if payload.doc_type == "invoice" else "REC"
        date_stamp = datetime.now().strftime("%Y%m%d")
        random_code = random.randint(1000, 9999)
        doc_num = f"{prefix}-{date_stamp}-{random_code}"
    else:
        doc_num = payload.document_number.strip()

    # 3. Calculate Totals Server-Side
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

    # 4. Render HTML Template
    template = env.get_template("document.html")
    rendered_html = template.render(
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

    # 5. Generate PDF Bytes & Save Backup Copy
    pdf_bytes = HTML(string=rendered_html).write_pdf()
    filename = f"{payload.doc_type}-{doc_num}.pdf"
    file_path = os.path.join(OUTPUT_DIR, filename)

    with open(file_path, "wb") as f:
        f.write(pdf_bytes)

    # 6. Return PDF Stream to Client
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )
