from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import inspect, text
from app.config import settings
from app.database import engine, Base, SessionLocal
import app.models  # Ensure all models are registered
from app.models.academic import AcademicOffering, generate_join_code

# Create database tables
Base.metadata.create_all(bind=engine)

def _ensure_join_code_schema():
    """Safely add and backfill academic_offerings.join_code for existing databases."""
    try:
        inspector = inspect(engine)
        if "academic_offerings" not in inspector.get_table_names():
            return
        cols = [c["name"] for c in inspector.get_columns("academic_offerings")]
        if "join_code" not in cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE academic_offerings ADD COLUMN join_code VARCHAR"))
                conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_academic_offerings_join_code ON academic_offerings (join_code)"))
        if "join_code_locked" not in cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE academic_offerings ADD COLUMN join_code_locked BOOLEAN DEFAULT 0 NOT NULL"))
        if "require_approval" not in cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE academic_offerings ADD COLUMN require_approval BOOLEAN DEFAULT 0 NOT NULL"))
        db = SessionLocal()
        try:
            missing = db.query(AcademicOffering).filter(
                (AcademicOffering.join_code.is_(None)) | (AcademicOffering.join_code == "")
            ).all()
            if missing:
                used = {
                    code for (code,) in db.query(AcademicOffering.join_code).filter(
                        AcademicOffering.join_code.isnot(None)
                    ).all()
                }
                for off in missing:
                    prefix = off.subject.subject_code if off.subject else ""
                    code = generate_join_code(prefix)
                    while code in used:
                        code = generate_join_code(prefix)
                    used.add(code)
                    off.join_code = code
                db.commit()
        finally:
            db.close()
    except Exception as e:
        print(f"[Schema Note] join_code migration skipped: {e}")

_ensure_join_code_schema()

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.VERSION,
    description="SnapClass AI: Classroom attendance platform using computer vision and faculty verification."
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Adjust for production origins
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from app.routers import auth, students, teachers, attendance, admin

app.include_router(auth.router, prefix=settings.API_PREFIX)
app.include_router(students.router, prefix=settings.API_PREFIX)
app.include_router(teachers.router, prefix=settings.API_PREFIX)
app.include_router(attendance.router, prefix=settings.API_PREFIX)
app.include_router(admin.router, prefix=settings.API_PREFIX)

@app.get("/")
def root():
    return {
        "app": settings.APP_NAME,
        "version": settings.VERSION,
        "status": "online",
        "docs_url": "/docs"
    }

@app.get(f"{settings.API_PREFIX}/health")
def healthcheck():
    return {"status": "healthy", "service": "snapclass-api"}
