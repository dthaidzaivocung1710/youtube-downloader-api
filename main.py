# main.py
from app import app  # giữ nguyên app logic của bạn

# Vercel dùng entrypoint module, có thể để thêm chạy dev
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000)
