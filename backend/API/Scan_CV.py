import os
import json
import re
import base64
import logging
import httpx
import pdfplumber
import docx2txt
import pytesseract
from io import BytesIO
from PIL import Image
from fastapi import APIRouter, UploadFile, File, Form, Depends, Request
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

# Import các thành phần nội bộ từ dự án của bạn
from backend.dataAndModels.config import get_db
from backend.API.getcandidate import print_candidate
from backend.dataAndModels.candidates_table import insert_candidates as insert 

router = APIRouter()

# Cấu hình đường dẫn file kết quả
CSV_FILE = os.path.join(os.path.dirname(__file__), "..", "results", "demo_data.csv")

# Cấu hình Gemini API (Sử dụng Header X-goog-api-key)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "AIzaSyDigUC7KifbZTvp9DJvYeRrHpwIkKlkNCE")
GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent"

# --- CÁC HÀM TIỆN ÍCH ---

def clean_text(text) -> str:
    """Làm sạch văn bản thô, loại bỏ xuống dòng thừa."""
    if text is None: return ""
    text = str(text).replace("\\n", " ").replace("\n", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()

def normalize_phone_number(phone: str) -> str:
    """Chuẩn hóa số điện thoại về định dạng 0xxx."""
    digits = re.sub(r'\D', '', phone)
    if digits.startswith("84"): digits = "0" + digits[2:]
    elif not digits.startswith("0") and len(digits) > 0: digits = "0" + digits
    return digits

# --- GỌI GEMINI API (Xử lý đa phương thức: Văn bản + Hình ảnh) ---

async def extract_cv_with_gemini(full_text: str = "", file_bytes: bytes | None = None, mime_type: str = None) -> dict:
    """Gửi dữ liệu CV sang Gemini và nhận về JSON đã trích xuất."""
    
    system_instruction = (
        "Bạn là chuyên gia trích xuất CV chuyên nghiệp. "
        "Hãy phân tích văn bản hoặc hình ảnh và trả về DUY NHẤT định dạng JSON, không giải thích. "
        "Nếu thiếu thông tin, hãy để giá trị là 'n/a'. "
        "Định dạng kinh nghiệm và học vấn dùng dấu | để phân cách các phần thông tin."
    )

    # Chuẩn bị danh sách các phần (parts) gửi cho AI
    parts = []
    
    # 1. Thêm câu lệnh và văn bản trích xuất thô
    parts.append({"text": f"{system_instruction}\n\nNội dung văn bản trích xuất được:\n{full_text[:10000]}"})

    # 2. Thêm dữ liệu hình ảnh/PDF gốc (Để AI tự nhìn nếu text bị lỗi font/OCR)
    if file_bytes and mime_type:
        parts.append({
            "inlineData": {
                "mimeType": mime_type,
                "data": base64.b64encode(file_bytes).decode("utf-8")
            }
        })

    # Cấu hình Header theo đúng yêu cầu xác thực của Google
    headers = {
        "Content-Type": "application/json",
        "X-goog-api-key": GEMINI_API_KEY
    }

    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.1  # Giảm độ nhiễu để kết quả JSON chính xác hơn
        }
    }

    try:
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(GEMINI_API_URL, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            
            if "candidates" in data and data["candidates"]:
                raw_json_text = data["candidates"][0]["content"]["parts"][0]["text"]
                return json.loads(raw_json_text)
    except Exception as e:
        logging.error(f"Lỗi gọi Gemini API: {e}")
    
    return {}

# --- ENDPOINT CHÍNH: XỬ LÝ UPLOAD CV ---

@router.post("/upload_cv")
async def upload_cv(
    fullName: str = Form(...),
    email: str = Form(...),
    phone: str = Form(...),
    position: str = Form(...),
    job_id: int = Form(...),    # Frontend (Recruitment.html) phải gửi job_id này
    file: UploadFile = File(...),
    db: Session = Depends(get_db)
):
    filename = file.filename
    file_bytes = await file.read()
    mime_type = file.content_type
    text_content = ""

    # 1. Trích xuất văn bản thô (Tùy định dạng file)
    try:
        if filename.lower().endswith(".pdf"):
            with pdfplumber.open(BytesIO(file_bytes)) as pdf:
                text_content = "\n".join([page.extract_text() or "" for page in pdf.pages])
        elif filename.lower().endswith(".docx"):
            text_content = docx2txt.process(BytesIO(file_bytes))
        elif filename.lower().endswith((".png", ".jpg", ".jpeg")):
            image = Image.open(BytesIO(file_bytes))
            text_content = pytesseract.image_to_string(image, lang="vie+eng")
    except Exception as e:
        logging.error(f"Lỗi đọc file {filename}: {e}")

    # 2. Gửi dữ liệu cho AI xử lý
    parsed_info = await extract_cv_with_gemini(text_content, file_bytes, mime_type)

    # 3. Tổng hợp bản ghi (Record)
    record = {
        "filename": filename,
        "file_size": len(file_bytes),
        "mimetype": mime_type,
        "filedata": base64.b64encode(file_bytes).decode("utf-8"),
        "cv_summary": parsed_info.get("cv_summary", "n/a"),
        "full_name": fullName,
        "job_id": job_id,
        "email": email,
        "phone": normalize_phone_number(phone),
        "address": parsed_info.get("address", "n/a"),
        "experience": parsed_info.get("experience", "n/a"),
        "education": parsed_info.get("education", "n/a"),
        "hard_skills": parsed_info.get("hard_skills", "n/a"),
        "soft_skills": parsed_info.get("soft_skills", "n/a"),
        "activities": parsed_info.get("activities", "n/a"),
        "certificates": parsed_info.get("certificates", "n/a"),
        "tools": parsed_info.get("tools", "n/a"),
        "position": position
    }

    # 4. Lưu thông tin vào Database
    try:
        insert(record, db)
        print_candidate(record) # Hiển thị tóm tắt ra console
    except Exception as e:
        logging.error(f"Lỗi lưu vào Database: {e}")

    # 5. Ghi vào file demo_data.csv (Định dạng Key: Value)
    try:
        os.makedirs(os.path.dirname(CSV_FILE), exist_ok=True)
        with open(CSV_FILE, "a", encoding="utf-8") as f:
            for key, value in record.items():
                if key == "filedata":
                    # Giữ nguyên chuỗi Base64 dài
                    f.write(f"{key}: {value}\n")
                else:
                    # Làm sạch các ký tự xuống dòng trong dữ liệu AI để không làm hỏng file CSV
                    clean_val = str(value).replace("\n", " ").replace("\r", "").strip()
                    f.write(f"{key}: {clean_val}\n")
            f.write("\n" + "="*50 + "\n\n") # Dấu phân cách giữa các ứng viên
    except Exception as e:
        logging.error(f"Lỗi ghi vào file CSV: {e}")

    return {"status": "success", "message": "Xử lý CV thành công", "parsed": record}