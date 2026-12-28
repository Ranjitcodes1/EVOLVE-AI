import os
import json
import uuid
from typing import List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Response, status
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.config import settings
from app.database import get_db
from app.models.user import Profile, Student
from app.models.academic import Department, Branch, Division, AcademicOffering, StudentEnrollment, TeacherOffering
from app.models.biometric import StudentFaceEmbedding
from app.models.attendance import AttendanceRecord, AttendanceSession
from app.schemas.student import StudentRegisterRequest, StudentResponse, JoinClassRequest
from app.schemas.attendance import (
    StudentAttendanceDashboardResponse,
    StudentSubjectAttendanceSummary,
    StudentAttendanceRecordItem
)
from app.services.auth_service import get_password_hash, get_current_user, require_roles
from app.services.vision_service import vision_service
from app.services.storage_service import storage_service

router = APIRouter(prefix="/students", tags=["Students"])

@router.post("/register", response_model=StudentResponse)
def register_student(payload: StudentRegisterRequest, db: Session = Depends(get_db)):
    clean_email = (payload.email or "").strip().lower()
    clean_urn = (payload.urn or "").strip().upper()

    # Check if this URN already exists (e.g., pre-registered via Faculty CSV Roster Import)
    existing_student = db.query(Student).filter(Student.urn.ilike(clean_urn)).first()
    is_claiming = False
    if existing_student:
        existing_prof = existing_student.profile
        if existing_prof and existing_prof.email.lower().endswith("@pending.evolve.edu"):
            # Allow student to claim their pre-registered CSV roster profile!
            email_conflict = db.query(Profile).filter(
                Profile.email.ilike(clean_email),
                Profile.id != existing_prof.id
            ).first()
            if email_conflict:
                raise HTTPException(status_code=400, detail="Institutional email is already registered")
            is_claiming = True
        else:
            raise HTTPException(status_code=400, detail="URN (University Registration Number) is already registered")
    else:
        if db.query(Profile).filter(Profile.email.ilike(clean_email)).first():
            raise HTTPException(status_code=400, detail="Institutional email is already registered")

    # Resolve or create Department -> Branch -> Division using the FULL scoped key (no cross-branch mixing)
    raw_dept = (payload.department_code or "CSE").strip()
    norm_dept = raw_dept.upper()
    if norm_dept in ["COMPUTER SCIENCE", "COMPUTER SCIENCE & ENGINEERING", "COMP", "CS", "CSE"]:
        dept_code = "CSE"
        dept_name = "Department of Computer Science & Engineering"
    else:
        dept_code = norm_dept
        dept_name = f"{raw_dept} Department"

    dept = db.query(Department).filter(Department.department_code.ilike(dept_code)).first()
    if not dept:
        dept = Department(department_code=dept_code, department_name=dept_name)
        db.add(dept)
        db.flush()

    target_branch = (payload.branch_code or dept_code).strip().upper()
    branch = db.query(Branch).filter(
        Branch.department_id == dept.id,
        Branch.branch_code.ilike(target_branch)
    ).first()
    if not branch:
        branch = db.query(Branch).filter(Branch.branch_code.ilike(target_branch)).first()
    if not branch:
        branch = Branch(
            department_id=dept.id,
            branch_code=target_branch,
            branch_name="Computer Science & Engineering" if target_branch == "CSE" else f"{target_branch} Engineering"
        )
        db.add(branch)
        db.flush()

    target_div_name = (payload.division_name or "A").strip().upper()
    target_sem = payload.semester or 3
    target_year = (payload.academic_year or "2026-2027").strip()

    division = db.query(Division).filter(
        Division.branch_id == branch.id,
        Division.division_name.ilike(target_div_name),
        Division.semester == target_sem,
        Division.academic_year == target_year
    ).first()
    if not division:
        division = Division(
            branch_id=branch.id,
            division_name=target_div_name,
            academic_year=target_year,
            semester=target_sem
        )
        db.add(division)
        db.flush()

    if is_claiming and existing_student is not None:
        profile = existing_student.profile
        profile.email = clean_email
        profile.password_hash = get_password_hash(payload.password)
        profile.status = "active"
        student = existing_student
        student.full_name = payload.full_name
        student.department_id = student.department_id or dept.id
        student.division_id = student.division_id or division.id
        student.academic_year = student.academic_year or target_year
        student.semester = student.semester or target_sem
        if payload.roll_number:
            student.roll_number = payload.roll_number
        db.flush()
    else:
        # Create profile
        profile = Profile(
            email=clean_email,
            password_hash=get_password_hash(payload.password),
            role="student",
            status="active"
        )
        db.add(profile)
        db.flush()

        # Create student
        student = Student(
            profile_id=profile.id,
            urn=clean_urn,
            full_name=payload.full_name,
            department_id=dept.id,
            division_id=division.id,
            academic_year=target_year,
            semester=target_sem,
            roll_number=payload.roll_number,
            status="active"
        )
        db.add(student)
        db.flush()

    # Auto-enroll ONLY into offerings actively chosen by a teacher for the exact same branch, division & semester
    offerings = (
        db.query(AcademicOffering)
        .join(TeacherOffering, TeacherOffering.offering_id == AcademicOffering.id)
        .join(Division, AcademicOffering.division_id == Division.id)
        .join(Branch, Division.branch_id == Branch.id)
        .filter(
            Branch.id == branch.id,
            Division.division_name.ilike(target_div_name),
            AcademicOffering.semester == target_sem,
        )
        .distinct()
        .all()
    )
    for off in offerings:
        existing_enr = db.query(StudentEnrollment).filter(
            StudentEnrollment.student_id == student.id,
            StudentEnrollment.offering_id == off.id
        ).first()
        if not existing_enr:
            db.add(StudentEnrollment(student_id=student.id, offering_id=off.id, status="enrolled"))

    db.commit()
    db.refresh(student)

    return StudentResponse(
        id=student.id,
        profile_id=student.profile_id,
        urn=student.urn,
        full_name=student.full_name,
        email=profile.email,
        branch_code=branch.branch_code,
        division_name=division.division_name,
        semester=student.semester,
        academic_year=student.academic_year,
        roll_number=student.roll_number,
        status=student.status,
        has_face_enrolled=False,
        created_at=student.created_at
    )

@router.get("/join-info/{join_code}")
def get_join_code_info(join_code: str, db: Session = Depends(get_db)):
    """Public safe preview for a scanned QR / invite link (no auth required)."""
    code = (join_code or "").strip().upper()
    offering = db.query(AcademicOffering).filter(
        AcademicOffering.join_code.ilike(code),
        AcademicOffering.status == "active"
    ).first()
    if not offering:
        raise HTTPException(status_code=404, detail=f"No active class found for join code '{code}'")

    teacher_assignment = offering.teacher_assignments[0] if offering.teacher_assignments else None
    teacher_name = teacher_assignment.teacher.full_name if teacher_assignment and teacher_assignment.teacher else "Faculty"

    return {
        "offering_id": offering.id,
        "join_code": offering.join_code,
        "subject_code": offering.subject.subject_code if offering.subject else "",
        "subject_name": offering.subject.subject_name if offering.subject else "",
        "branch_code": offering.division.branch.branch_code if offering.division and offering.division.branch else "",
        "division_name": offering.division.division_name if offering.division else "",
        "semester": offering.semester,
        "teacher_name": teacher_name,
        "join_code_locked": bool(offering.join_code_locked),
        "require_approval": bool(offering.require_approval),
    }

@router.post("/join")
def join_class_by_code(
    payload: JoinClassRequest,
    current_user: Profile = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Teacher-led self-enrollment: join a specific class offering using its unique join code."""
    student = db.query(Student).filter(Student.profile_id == current_user.id).first()
    if not student:
        raise HTTPException(status_code=403, detail="Only students can join a class using a join code")

    code = (payload.join_code or "").strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="Please enter a valid class join code")

    offering = db.query(AcademicOffering).filter(
        AcademicOffering.join_code.ilike(code),
        AcademicOffering.status == "active"
    ).first()
    if not offering:
        raise HTTPException(status_code=404, detail=f"No active class found for join code '{code}'")
    if offering.join_code_locked:
        raise HTTPException(status_code=403, detail="Enrollment for this class is currently locked by faculty.")

    existing = db.query(StudentEnrollment).filter(
        StudentEnrollment.student_id == student.id,
        StudentEnrollment.offering_id == offering.id
    ).first()
    subj_label = f"{offering.subject.subject_code} - {offering.subject.subject_name}" if offering.subject else "class"

    if existing:
        if existing.status == "enrolled":
            res_status = "already_enrolled"
            message = f"You are already enrolled in {subj_label}."
        elif existing.status == "pending":
            res_status = "pending"
            message = f"Your request to join {subj_label} is still pending faculty approval."
        else:
            existing.status = "pending" if offering.require_approval else "enrolled"
            db.commit()
            res_status = existing.status
            message = (
                f"Request sent to join {subj_label}. Waiting for faculty approval."
                if res_status == "pending"
                else f"Joined {subj_label}!"
            )
    else:
        new_status = "pending" if offering.require_approval else "enrolled"
        db.add(StudentEnrollment(student_id=student.id, offering_id=offering.id, status=new_status))
        db.commit()
        res_status = new_status
        message = (
            f"Request sent to join {subj_label}. Waiting for faculty approval."
            if new_status == "pending"
            else f"Joined {subj_label}!"
        )

    return {
        "status": res_status,
        "message": message,
        "offering_id": offering.id,
        "subject_code": offering.subject.subject_code if offering.subject else "",
        "subject_name": offering.subject.subject_name if offering.subject else "",
        "branch_code": offering.division.branch.branch_code if offering.division and offering.division.branch else "",
        "division_name": offering.division.division_name if offering.division else "",
        "semester": offering.semester,
        "join_code": offering.join_code,
    }

@router.post("/face-enrollment")
async def enroll_face(
    file: UploadFile = File(...),
    current_user: Profile = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    # Verify student identity
    student = db.query(Student).filter(Student.profile_id == current_user.id).first()
    if not student:
        raise HTTPException(status_code=403, detail="Student profile not found for this account")

    image_bytes = await file.read()
    if len(image_bytes) == 0:
        raise HTTPException(status_code=400, detail="Empty image file received")

    try:
        extraction = vision_service.extract_enrollment_face(image_bytes)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Save enrollment portrait via StorageService (Local or S3)
    object_key = storage_service.save_student_enrollment(
        student_id=student.id,
        file_bytes=image_bytes,
        filename=file.filename or "portrait.jpg"
    )

    # Deactivate prior embeddings
    db.query(StudentFaceEmbedding).filter(StudentFaceEmbedding.student_id == student.id).update({"active": False})

    # Store new ArcFace biometric embedding
    embedding_record = StudentFaceEmbedding(
        student_id=student.id,
        model_name=extraction.get("model", "arcface_512d"),
        model_version="1.0",
        embedding_dim=extraction.get("dimension", 512),
        embedding_json=json.dumps(extraction["embedding"]),
        photo_object_key=object_key,
        active=True
    )
    db.add(embedding_record)
    db.commit()

    return {
        "status": "success",
        "message": "Face enrolled successfully and 512-d biometric template stored securely.",
        "student_id": student.id,
        "model": extraction.get("model"),
        "dimension": extraction.get("dimension", 512),
        "confidence": extraction.get("confidence")
    }

@router.get("/me/portrait")
def get_my_portrait(
    current_user: Profile = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Secure Authenticated Stream for Student Enrollment Portrait."""
    student = db.query(Student).filter(Student.profile_id == current_user.id).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")

    embedding_record = db.query(StudentFaceEmbedding).filter(
        StudentFaceEmbedding.student_id == student.id,
        StudentFaceEmbedding.active == True
    ).first()

    if not embedding_record or not embedding_record.photo_object_key:
        raise HTTPException(status_code=404, detail="No active biometric portrait enrolled")

    try:
        data = storage_service.get_file(embedding_record.photo_object_key)
        return Response(content=data, media_type="image/jpeg")
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Portrait image not available in storage: {e}")

@router.get("/me", response_model=StudentResponse)
def get_student_profile(
    current_user: Profile = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    student = db.query(Student).filter(Student.profile_id == current_user.id).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")

    has_emb = db.query(StudentFaceEmbedding).filter(
        StudentFaceEmbedding.student_id == student.id,
        StudentFaceEmbedding.active == True
    ).first() is not None

    return StudentResponse(
        id=student.id,
        profile_id=student.profile_id,
        urn=student.urn,
        full_name=student.full_name,
        email=current_user.email,
        branch_code=student.division.branch.branch_code if student.division and student.division.branch else None,
        division_name=student.division.division_name if student.division else None,
        semester=student.semester,
        academic_year=student.academic_year,
        roll_number=student.roll_number,
        status=student.status,
        has_face_enrolled=has_emb,
        created_at=student.created_at
    )

@router.get("/me/attendance", response_model=StudentAttendanceDashboardResponse)
def get_my_attendance(
    current_user: Profile = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    student = db.query(Student).filter(Student.profile_id == current_user.id).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")

    # Fetch confirmed attendance records
    records = db.query(AttendanceRecord, AttendanceSession).join(
        AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id
    ).filter(
        AttendanceRecord.student_id == student.id,
        AttendanceSession.status == "confirmed"
    ).order_by(AttendanceSession.session_date.desc()).all()

    total_classes = len(records)
    attended_classes = sum(1 for r, s in records if r.status in ["present", "late"])
    overall_pct = round((attended_classes / total_classes * 100), 1) if total_classes > 0 else 0.0

    import math
    if total_classes == 0:
        safe_miss_overall = 0
        recovery_needed_overall = 0
    elif overall_pct >= 75.0:
        safe_miss_overall = max(0, int((attended_classes - 0.75 * total_classes) // 0.75))
        recovery_needed_overall = 0
    else:
        safe_miss_overall = 0
        recovery_needed_overall = max(1, math.ceil((0.75 * total_classes - attended_classes) / 0.25))

    # Only display offerings the student is actively enrolled in (bound when a teacher chooses a matching subject)
    enrolled_offerings = [
        e.offering for e in db.query(StudentEnrollment).filter(
            StudentEnrollment.student_id == student.id,
            StudentEnrollment.status == "enrolled"
        ).all() if e.offering
    ]
    all_offerings_map = {off.id: off for off in enrolled_offerings}

    subjects_map = {}
    for off in all_offerings_map.values():
        if off.subject:
            code = off.subject.subject_code
            name = off.subject.subject_name
            if code not in subjects_map:
                subjects_map[code] = {"name": name, "total": 0, "attended": 0}

    recent_list = []
    for r, s in records:
        offering = s.offering
        subj_code = offering.subject.subject_code if offering and offering.subject else "GEN"
        subj_name = offering.subject.subject_name if offering and offering.subject else "General"

        if subj_code not in subjects_map:
            subjects_map[subj_code] = {"name": subj_name, "total": 0, "attended": 0}

        subjects_map[subj_code]["total"] += 1
        if r.status in ["present", "late"]:
            subjects_map[subj_code]["attended"] += 1

        recent_list.append(StudentAttendanceRecordItem(
            session_id=s.id,
            subject_code=subj_code,
            subject_name=subj_name,
            session_date=s.session_date,
            status=r.status,
            marking_method=r.marking_method,
            review_state=r.review_state
        ))

    subject_summaries = []
    for code, s_data in subjects_map.items():
        tot = s_data["total"]
        att = s_data["attended"]
        pct = round((att / tot * 100), 1) if tot > 0 else 0.0

        if tot == 0:
            sub_safe_miss = 0
            sub_recovery = 0
        elif pct >= 75.0:
            sub_safe_miss = max(0, int((att - 0.75 * tot) // 0.75))
            sub_recovery = 0
        else:
            sub_safe_miss = 0
            sub_recovery = max(1, math.ceil((0.75 * tot - att) / 0.25))

        subject_summaries.append(StudentSubjectAttendanceSummary(
            subject_code=code,
            subject_name=s_data["name"],
            total_classes=tot,
            attended_classes=att,
            attendance_percentage=pct,
            safe_missable_classes=sub_safe_miss,
            recovery_classes_needed=sub_recovery
        ))

    return StudentAttendanceDashboardResponse(
        student_id=student.id,
        full_name=student.full_name,
        urn=student.urn,
        division_name=student.division.division_name if student.division else None,
        semester=student.semester,
        academic_year=student.academic_year,
        roll_number=student.roll_number,
        overall_percentage=overall_pct,
        total_classes=total_classes,
        attended_classes=attended_classes,
        safe_missable_classes=safe_miss_overall,
        recovery_classes_needed=recovery_needed_overall,
        subject_summaries=subject_summaries,
        recent_records=recent_list[:60]
    )
