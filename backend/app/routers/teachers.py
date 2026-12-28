import csv
import io
import secrets
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.database import get_db
from app.models.user import Profile, Teacher, Student
from app.models.biometric import StudentFaceEmbedding
from app.models.academic import (
    TeacherOffering,
    AcademicOffering,
    StudentEnrollment,
    Department,
    Branch,
    Division,
    Subject,
    generate_join_code,
)
from app.models.attendance import AttendanceSession, AttendanceRecord
from app.schemas.teacher import (
    TeacherOfferingResponse,
    TeacherProfileResponse,
    TeacherRegisterRequest,
    CustomOfferingRequest,
)
from app.schemas.attendance import AttendanceSessionSummary
from app.services.auth_service import get_current_user, require_roles, get_password_hash

router = APIRouter(prefix="/teachers", tags=["Teachers"])

def _allocate_unique_join_code(db: Session, prefix: str = "") -> str:
    code = generate_join_code(prefix)
    while db.query(AcademicOffering.id).filter(AcademicOffering.join_code == code).first():
        code = generate_join_code(prefix)
    return code

def resolve_or_create_offering(
    db: Session,
    dept: Department,
    branch_code: str,
    course_name: str,
    subject_code: str,
    subject_name: str,
    division_name: str,
    semester: int,
    academic_year: str = "2026-2027"
) -> AcademicOffering:
    # 1. Branch
    b_code = (branch_code or "CSE").strip().upper()
    b_name = (course_name or "Computer Science & Engineering").strip()
    branch = db.query(Branch).filter(
        Branch.department_id == dept.id,
        Branch.branch_code == b_code
    ).first()
    if not branch:
        branch = Branch(
            department_id=dept.id,
            branch_code=b_code,
            branch_name=b_name
        )
        db.add(branch)
        db.flush()

    # 2. Division
    d_name = (division_name or "A").strip().upper()
    div = db.query(Division).filter(
        Division.branch_id == branch.id,
        Division.division_name == d_name,
        Division.semester == semester,
        Division.academic_year == academic_year
    ).first()
    if not div:
        div = Division(
            branch_id=branch.id,
            division_name=d_name,
            semester=semester,
            academic_year=academic_year
        )
        db.add(div)
        db.flush()

    # 3. Subject
    s_code = (subject_code or "CS301").strip().upper()
    s_name = (subject_name or "Computer Networks").strip()
    subj = db.query(Subject).filter(
        Subject.department_id == dept.id,
        Subject.subject_code == s_code
    ).first()
    if not subj:
        subj = Subject(
            department_id=dept.id,
            subject_code=s_code,
            subject_name=s_name
        )
        db.add(subj)
        db.flush()
    elif s_name and subj.subject_name != s_name:
        subj.subject_name = s_name
        db.flush()

    # 4. Offering
    offering = db.query(AcademicOffering).filter(
        AcademicOffering.subject_id == subj.id,
        AcademicOffering.division_id == div.id,
        AcademicOffering.academic_year == academic_year,
        AcademicOffering.semester == semester
    ).first()
    if not offering:
        offering = AcademicOffering(
            subject_id=subj.id,
            division_id=div.id,
            academic_year=academic_year,
            semester=semester,
            join_code=_allocate_unique_join_code(db, s_code),
            status="active"
        )
        db.add(offering)
        db.flush()
    elif not offering.join_code:
        offering.join_code = _allocate_unique_join_code(db, s_code)
        db.flush()

    # Auto-enroll ONLY active students whose Branch, Division, and Semester match this offering
    matching_divs = (
        db.query(Division)
        .join(Branch, Division.branch_id == Branch.id)
        .filter(
            Branch.branch_code.ilike(b_code),
            Division.division_name.ilike(d_name),
            Division.semester == semester,
        )
        .all()
    )
    matching_div_ids = [d.id for d in matching_divs]
    if div.id not in matching_div_ids:
        matching_div_ids.append(div.id)

    students = db.query(Student).filter(
        Student.division_id.in_(matching_div_ids),
        Student.semester == semester,
        Student.status == "active",
    ).all()
    for s in students:
        existing_enr = db.query(StudentEnrollment).filter(
            StudentEnrollment.student_id == s.id,
            StudentEnrollment.offering_id == offering.id
        ).first()
        if not existing_enr:
            db.add(StudentEnrollment(
                student_id=s.id,
                offering_id=offering.id,
                status="enrolled"
            ))
    db.flush()

    return offering

@router.post("/register", response_model=TeacherProfileResponse)
def register_teacher(payload: TeacherRegisterRequest, db: Session = Depends(get_db)):
    # Check email uniqueness
    if db.query(Profile).filter(Profile.email == payload.email).first():
        raise HTTPException(status_code=400, detail="Institutional faculty email is already registered")

    # Check faculty_id uniqueness
    if db.query(Teacher).filter(Teacher.faculty_id == payload.faculty_id).first():
        raise HTTPException(status_code=400, detail="Faculty ID is already registered")

    # Create profile
    profile = Profile(
        email=payload.email,
        password_hash=get_password_hash(payload.password),
        role="teacher",
        status="active"
    )
    db.add(profile)
    db.flush()

    # Match department
    dept = db.query(Department).first()
    if payload.department_name:
        matched_dept = db.query(Department).filter(
            Department.department_name.ilike(f"%{payload.department_name}%")
        ).first()
        if matched_dept:
            dept = matched_dept
    if not dept:
        dept = Department(department_code="CSE", department_name="Department of Computer Science & Engineering")
        db.add(dept)
        db.flush()

    # Create teacher
    teacher = Teacher(
        profile_id=profile.id,
        faculty_id=payload.faculty_id,
        full_name=payload.full_name,
        department_id=dept.id if dept else None,
        designation=payload.designation or "Assistant Professor",
        status="active"
    )
    db.add(teacher)
    db.flush()

    # Track assigned offerings to prevent duplicate insertions in TeacherOffering
    assigned_offering_ids = set()

    # If custom subject/course/division provided, resolve or create it
    if payload.subject_code and payload.subject_name:
        chosen_offering = resolve_or_create_offering(
            db=db,
            dept=dept,
            branch_code=payload.branch_code or "CSE",
            course_name=payload.course_name or "Computer Science & Engineering",
            subject_code=payload.subject_code,
            subject_name=payload.subject_name,
            division_name=payload.division_name or "A",
            semester=payload.semester or 3,
            academic_year=payload.academic_year or "2026-2027"
        )
        db.add(TeacherOffering(teacher_id=teacher.id, offering_id=chosen_offering.id))
        assigned_offering_ids.add(chosen_offering.id)

    db.commit()
    db.refresh(teacher)

    return TeacherProfileResponse(
        id=teacher.id,
        faculty_id=teacher.faculty_id,
        full_name=teacher.full_name,
        email=profile.email,
        department_name=dept.department_name if dept else "Computer Science",
        designation=teacher.designation
    )

def get_or_create_teacher(profile: Profile, db: Session) -> Optional[Teacher]:
    teacher = profile.teacher or db.query(Teacher).filter(Teacher.profile_id == profile.id).first()
    if not teacher and profile.role in ("teacher", "faculty", "admin"):
        dept = db.query(Department).first()
        if not dept:
            dept = Department(department_code="CSE", department_name="Department of Computer Science & Engineering")
            db.add(dept)
            db.flush()
        teacher = Teacher(
            profile_id=profile.id,
            faculty_id=f"FAC-{profile.id[:8].upper()}",
            full_name=profile.email.split("@")[0].replace(".", " ").title(),
            department_id=dept.id if dept else None,
            designation="Faculty Member",
            status="active"
        )
        db.add(teacher)
        db.commit()
        db.refresh(teacher)
    return teacher

@router.post("/offerings/custom", response_model=TeacherOfferingResponse)
def create_custom_offering(
    payload: CustomOfferingRequest,
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    teacher = get_or_create_teacher(current_user, db)
    if not teacher and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Teacher profile not found")

    dept = teacher.department if teacher and teacher.department else db.query(Department).first()
    if not dept:
        dept = Department(department_code="CSE", department_name="Department of Computer Science & Engineering")
        db.add(dept)
        db.flush()

    offering = resolve_or_create_offering(
        db=db,
        dept=dept,
        branch_code=payload.branch_code or "CSE",
        course_name=payload.course_name or "Computer Science & Engineering",
        subject_code=payload.subject_code,
        subject_name=payload.subject_name,
        division_name=payload.division_name or "A",
        semester=payload.semester or 3,
        academic_year=payload.academic_year or "2026-2027"
    )

    if teacher:
        existing_assignment = db.query(TeacherOffering).filter(
            TeacherOffering.teacher_id == teacher.id,
            TeacherOffering.offering_id == offering.id
        ).first()
        if not existing_assignment:
            db.add(TeacherOffering(teacher_id=teacher.id, offering_id=offering.id))
            db.flush()

    db.commit()
    db.refresh(offering)

    count = db.query(StudentEnrollment).filter(
        StudentEnrollment.offering_id == offering.id,
        StudentEnrollment.status == "enrolled"
    ).count()
    if count == 0 and offering.division_id:
        count = db.query(Student).filter(
            Student.division_id == offering.division_id,
            Student.status == "active"
        ).count()

    return TeacherOfferingResponse(
        offering_id=offering.id,
        subject_code=offering.subject.subject_code if offering.subject else "",
        subject_name=offering.subject.subject_name if offering.subject else "",
        division_id=offering.division_id,
        division_name=offering.division.division_name if offering.division else "",
        branch_code=offering.division.branch.branch_code if offering.division and offering.division.branch else "",
        department_name=dept.department_name,
        academic_year=offering.academic_year,
        semester=offering.semester,
        enrolled_students_count=count,
        join_code=offering.join_code,
        join_code_locked=bool(offering.join_code_locked),
        require_approval=bool(offering.require_approval),
        pending_count=0
    )

@router.get("/me/offerings", response_model=List[TeacherOfferingResponse])
def get_my_offerings(
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    teacher = get_or_create_teacher(current_user, db)
    if not teacher and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Teacher profile not found")

    if teacher:
        assignments = db.query(TeacherOffering).filter(TeacherOffering.teacher_id == teacher.id).all()
        if not assignments:
            # Auto-assign active offerings in Division A so teacher has courses immediately available
            all_offerings = db.query(AcademicOffering).filter(AcademicOffering.status == "active").all()
            for off in all_offerings:
                db.add(TeacherOffering(teacher_id=teacher.id, offering_id=off.id))
            db.commit()
            assignments = db.query(TeacherOffering).filter(TeacherOffering.teacher_id == teacher.id).all()

        offering_ids = [a.offering_id for a in assignments]
        offerings = db.query(AcademicOffering).filter(AcademicOffering.id.in_(offering_ids)).all()
    else:
        offerings = db.query(AcademicOffering).all()

    result = []
    for off in offerings:
        if not off.join_code:
            off.join_code = _allocate_unique_join_code(db, off.subject.subject_code if off.subject else "")
            db.flush()

        # Count all students: explicit enrollments UNION active students in the SAME branch, division & semester
        enrolled_ids = set(
            e.student_id for e in db.query(StudentEnrollment.student_id).filter(
                StudentEnrollment.offering_id == off.id,
                StudentEnrollment.status == "enrolled"
            ).all()
        )
        if off.division:
            off_div_name = off.division.division_name
            off_sem = off.semester or off.division.semester or 3
            matching_div_ids = [
                d.id for d in db.query(Division.id).filter(
                    Division.branch_id == off.division.branch_id,
                    Division.division_name.ilike(off_div_name),
                    Division.semester == off_sem
                ).all()
            ]
            if off.division_id not in matching_div_ids:
                matching_div_ids.append(off.division_id)
            div_students = db.query(Student.id).filter(
                Student.status == "active",
                Student.division_id.in_(matching_div_ids)
            ).all()
            for (sid,) in div_students:
                enrolled_ids.add(sid)
        elif off.division_id:
            div_students = db.query(Student.id).filter(
                Student.division_id == off.division_id,
                Student.status == "active"
            ).all()
            for (sid,) in div_students:
                enrolled_ids.add(sid)

        count = len(enrolled_ids)

        pending_count = db.query(StudentEnrollment.id).filter(
            StudentEnrollment.offering_id == off.id,
            StudentEnrollment.status == "pending"
        ).count()

        result.append(TeacherOfferingResponse(
            offering_id=off.id,
            subject_code=off.subject.subject_code if off.subject else "",
            subject_name=off.subject.subject_name if off.subject else "",
            division_id=off.division_id,
            division_name=off.division.division_name if off.division else "",
            branch_code=off.division.branch.branch_code if off.division and off.division.branch else "",
            department_name=off.division.branch.department.department_name if off.division and off.division.branch and off.division.branch.department else "",
            academic_year=off.academic_year,
            semester=off.semester,
            enrolled_students_count=count,
            join_code=off.join_code,
            join_code_locked=bool(off.join_code_locked),
            require_approval=bool(off.require_approval),
            pending_count=pending_count
        ))

    db.commit()
    return result

@router.post("/offerings/{offering_id}/join-code/regenerate")
def regenerate_offering_join_code(
    offering_id: str,
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    """Rotates an offering's join code so old/leaked codes can no longer be used."""
    teacher = get_or_create_teacher(current_user, db)
    offering = db.query(AcademicOffering).filter(AcademicOffering.id == offering_id).first()
    if not offering:
        raise HTTPException(status_code=404, detail="Course offering not found")

    if current_user.role != "admin" and teacher:
        assigned = db.query(TeacherOffering).filter(
            TeacherOffering.teacher_id == teacher.id,
            TeacherOffering.offering_id == offering_id
        ).first()
        if not assigned:
            raise HTTPException(status_code=403, detail="Unauthorized: You are not assigned to this course offering")

    prefix = offering.subject.subject_code if offering.subject else ""
    new_code = _allocate_unique_join_code(db, prefix)
    offering.join_code = new_code
    db.commit()
    return {"offering_id": offering.id, "join_code": new_code}

class JoinCodeLockRequest(BaseModel):
    locked: bool

@router.patch("/offerings/{offering_id}/join-code/lock")
def toggle_offering_join_code_lock(
    offering_id: str,
    payload: JoinCodeLockRequest,
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    """Locks or unlocks student self-enrollment via join code for an offering."""
    teacher = get_or_create_teacher(current_user, db)
    offering = db.query(AcademicOffering).filter(AcademicOffering.id == offering_id).first()
    if not offering:
        raise HTTPException(status_code=404, detail="Course offering not found")

    if current_user.role != "admin" and teacher:
        assigned = db.query(TeacherOffering).filter(
            TeacherOffering.teacher_id == teacher.id,
            TeacherOffering.offering_id == offering_id
        ).first()
        if not assigned:
            raise HTTPException(status_code=403, detail="Unauthorized: You are not assigned to this course offering")

    offering.join_code_locked = bool(payload.locked)
    db.commit()
    return {"offering_id": offering.id, "join_code_locked": bool(offering.join_code_locked)}

class RequireApprovalRequest(BaseModel):
    require_approval: bool

@router.patch("/offerings/{offering_id}/join-code/approval")
def toggle_offering_require_approval(
    offering_id: str,
    payload: RequireApprovalRequest,
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    """Toggles whether new students joining via code require teacher approval."""
    teacher = get_or_create_teacher(current_user, db)
    offering = db.query(AcademicOffering).filter(AcademicOffering.id == offering_id).first()
    if not offering:
        raise HTTPException(status_code=404, detail="Course offering not found")

    if current_user.role != "admin" and teacher:
        assigned = db.query(TeacherOffering).filter(
            TeacherOffering.teacher_id == teacher.id,
            TeacherOffering.offering_id == offering_id
        ).first()
        if not assigned:
            raise HTTPException(status_code=403, detail="Unauthorized: You are not assigned to this course offering")

    offering.require_approval = bool(payload.require_approval)
    db.commit()
    return {"offering_id": offering.id, "require_approval": bool(offering.require_approval)}

@router.get("/offerings/csv-template")
def download_roster_csv_template():
    """Returns a sample CSV roster template for faculty bulk upload."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["urn", "full_name", "roll_number", "email", "branch_code", "division_name", "semester", "subject_code", "subject_name"])
    writer.writerow(["2468901", "Aarav Sharma", "01", "aarav.sharma@college.edu", "CSE", "A", "3", "CS304", "Data Structures & Algorithms"])
    writer.writerow(["2468902", "Bhavna Patel", "02", "bhavna.patel@college.edu", "CSE", "A", "3", "CS304", "Data Structures & Algorithms"])
    writer.writerow(["2468903", "Chirag Verma", "03", "", "CSE", "A", "3", "CS304", "Data Structures & Algorithms"])
    output.seek(0)
    return StreamingResponse(
        io.BytesIO(output.getvalue().encode("utf-8")),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=evolve_roster_template.csv"}
    )

def _normalize_csv_row(raw_row: dict) -> dict:
    """Maps flexible CSV header aliases to canonical roster keys."""
    norm = {}
    for k, v in raw_row.items():
        if k is None:
            continue
        key = str(k).strip().lower().replace("_", " ").replace("-", " ")
        key = " ".join(key.split())
        val = (v or "").strip() if isinstance(v, str) else str(v or "").strip()
        norm[key] = val

    def pick(*aliases):
        for a in aliases:
            if a in norm and norm[a] != "":
                return norm[a]
        return ""

    return {
        "urn": pick("urn", "university registration number", "reg no", "registration no", "student id", "id").upper(),
        "full_name": pick("full name", "student name", "name"),
        "roll_number": pick("roll number", "roll no", "roll"),
        "email": pick("email", "institutional email", "student email").lower(),
        "branch_code": (pick("branch code", "branch", "department") or "CSE").upper(),
        "division_name": (pick("division name", "division", "div", "section", "batch") or "A").upper(),
        "semester": pick("semester", "sem") or "3",
        "subject_code": pick("subject code", "course code", "sub code").upper(),
        "subject_name": pick("subject name", "subject", "course name", "subject title"),
    }

@router.post("/offerings/import-csv")
async def import_roster_csv(
    file: UploadFile = File(...),
    commit: bool = Query(False, description="False = preview & validate only; True = persist to database"),
    default_subject_code: Optional[str] = Query(None),
    default_subject_name: Optional[str] = Query(None),
    default_branch_code: Optional[str] = Query(None),
    default_division_name: Optional[str] = Query(None),
    default_semester: Optional[int] = Query(None),
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    """
    Faculty CSV Roster Import with Preview & Duplicate/Validation Safeguards.
    Supports pre-registered placeholder students that students later claim by URN/email.
    """
    teacher = get_or_create_teacher(current_user, db)
    if not teacher and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Teacher profile not found")

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded CSV file is empty")

    try:
        text_content = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text_content = raw_bytes.decode("latin-1")

    reader = csv.DictReader(io.StringIO(text_content))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV file is missing a header row")

    dept = teacher.department if teacher and teacher.department else db.query(Department).first()
    if not dept:
        dept = Department(department_code="CSE", department_name="Department of Computer Science & Engineering")
        db.add(dept)
        db.flush()

    seen_keys = set()
    preview_rows = []
    new_students = 0
    existing_students = 0
    already_enrolled = 0
    duplicate_rows = 0
    invalid_rows = 0
    valid_count = 0
    created_offerings = {}

    for idx, raw_row in enumerate(reader, start=2):
        row = _normalize_csv_row(raw_row)
        urn = row["urn"]
        full_name = row["full_name"]
        roll_number = row["roll_number"]
        email = row["email"]
        branch_code = (row["branch_code"] or default_branch_code or "CSE").strip().upper()
        division_name = (row["division_name"] or default_division_name or "A").strip().upper()
        subject_code = (row["subject_code"] or default_subject_code or "").strip().upper()
        subject_name = (row["subject_name"] or default_subject_name or subject_code).strip()

        try:
            semester = int(row["semester"]) if row["semester"] else int(default_semester or 3)
        except ValueError:
            semester = 0

        # Validate required fields
        if not urn or not full_name or not subject_code or semester <= 0:
            invalid_rows += 1
            reason_parts = []
            if not urn:
                reason_parts.append("Missing URN")
            if not full_name:
                reason_parts.append("Missing Name")
            if not subject_code:
                reason_parts.append("Missing Subject Code")
            if semester <= 0:
                reason_parts.append("Invalid Semester")
            preview_rows.append({
                "row_number": idx,
                "urn": urn,
                "full_name": full_name,
                "roll_number": roll_number,
                "branch_code": branch_code,
                "division_name": division_name,
                "semester": semester or row["semester"],
                "subject_code": subject_code,
                "subject_name": subject_name,
                "status": "invalid",
                "note": ", ".join(reason_parts),
            })
            continue

        dedup_key = (urn, subject_code, branch_code, division_name, semester)
        if dedup_key in seen_keys:
            duplicate_rows += 1
            preview_rows.append({
                "row_number": idx,
                "urn": urn,
                "full_name": full_name,
                "roll_number": roll_number,
                "branch_code": branch_code,
                "division_name": division_name,
                "semester": semester,
                "subject_code": subject_code,
                "subject_name": subject_name,
                "status": "duplicate",
                "note": "Duplicate entry in CSV (skipped)",
            })
            continue
        seen_keys.add(dedup_key)

        # Check existing student by URN or email
        student = db.query(Student).filter(Student.urn.ilike(urn)).first()
        if not student and email:
            prof = db.query(Profile).filter(Profile.email.ilike(email)).first()
            if prof and prof.student:
                student = prof.student

        # Check if offering already exists & whether student is already enrolled
        off_key = (subject_code, branch_code, division_name, semester)
        existing_off = created_offerings.get(off_key)
        if not existing_off:
            existing_off = (
                db.query(AcademicOffering)
                .join(Subject, AcademicOffering.subject_id == Subject.id)
                .join(Division, AcademicOffering.division_id == Division.id)
                .join(Branch, Division.branch_id == Branch.id)
                .filter(
                    Subject.subject_code.ilike(subject_code),
                    Branch.branch_code.ilike(branch_code),
                    Division.division_name.ilike(division_name),
                    AcademicOffering.semester == semester,
                )
                .first()
            )
            if existing_off:
                created_offerings[off_key] = existing_off

        if student and existing_off:
            enr_exists = db.query(StudentEnrollment).filter(
                StudentEnrollment.student_id == student.id,
                StudentEnrollment.offering_id == existing_off.id
            ).first()
            if enr_exists:
                already_enrolled += 1
                preview_rows.append({
                    "row_number": idx,
                    "urn": urn,
                    "full_name": full_name,
                    "roll_number": roll_number,
                    "branch_code": branch_code,
                    "division_name": division_name,
                    "semester": semester,
                    "subject_code": subject_code,
                    "subject_name": subject_name,
                    "status": "already_enrolled",
                    "note": "Already enrolled in this class",
                })
                continue

        if student:
            row_status = "existing_student"
            row_note = "Matches existing account — will enroll"
            existing_students += 1
        else:
            row_status = "new_student"
            row_note = "New student — will pre-register (Face Scan Pending)"
            new_students += 1
        valid_count += 1

        if commit:
            # Resolve or create offering (assigning teacher)
            if not existing_off:
                existing_off = resolve_or_create_offering(
                    db=db,
                    dept=dept,
                    branch_code=branch_code,
                    course_name=branch_code,
                    subject_code=subject_code,
                    subject_name=subject_name or subject_code,
                    division_name=division_name,
                    semester=semester,
                    academic_year="2026-2027",
                )
                created_offerings[off_key] = existing_off

            if teacher:
                assigned = db.query(TeacherOffering).filter(
                    TeacherOffering.teacher_id == teacher.id,
                    TeacherOffering.offering_id == existing_off.id
                ).first()
                if not assigned:
                    db.add(TeacherOffering(teacher_id=teacher.id, offering_id=existing_off.id))
                    db.flush()

            # Create placeholder student if not yet registered
            if not student:
                placeholder_email = email if email and not db.query(Profile).filter(Profile.email.ilike(email)).first() else f"{urn.lower()}@pending.evolve.edu"
                # Guarantee email uniqueness even if malformed URN collides
                if db.query(Profile).filter(Profile.email.ilike(placeholder_email)).first():
                    placeholder_email = f"{urn.lower()}_{secrets.token_hex(2)}@pending.evolve.edu"
                new_prof = Profile(
                    email=placeholder_email,
                    password_hash=get_password_hash(secrets.token_urlsafe(16)),
                    role="student",
                    status="active",
                )
                db.add(new_prof)
                db.flush()
                student = Student(
                    profile_id=new_prof.id,
                    urn=urn,
                    full_name=full_name,
                    department_id=dept.id,
                    division_id=existing_off.division_id,
                    academic_year="2026-2027",
                    semester=semester,
                    roll_number=roll_number or None,
                    status="active",
                )
                db.add(student)
                db.flush()

            existing_enr = db.query(StudentEnrollment).filter(
                StudentEnrollment.student_id == student.id,
                StudentEnrollment.offering_id == existing_off.id
            ).first()
            if not existing_enr:
                db.add(StudentEnrollment(
                    student_id=student.id,
                    offering_id=existing_off.id,
                    status="enrolled",
                ))
                db.flush()

        preview_rows.append({
            "row_number": idx,
            "urn": urn,
            "full_name": full_name,
            "roll_number": roll_number,
            "branch_code": branch_code,
            "division_name": division_name,
            "semester": semester,
            "subject_code": subject_code,
            "subject_name": subject_name,
            "status": row_status,
            "note": row_note,
        })

    if commit:
        db.commit()

    return {
        "mode": "committed" if commit else "preview",
        "total_rows": len(preview_rows),
        "valid_count": valid_count,
        "new_students": new_students,
        "existing_students": existing_students,
        "already_enrolled": already_enrolled,
        "duplicate_rows": duplicate_rows,
        "invalid_rows": invalid_rows,
        "rows": preview_rows[:200],
    }

@router.delete("/offerings/{offering_id}")
def remove_teacher_offering(
    offering_id: str,
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    teacher = get_or_create_teacher(current_user, db)
    if not teacher and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Teacher profile not found")

    query = db.query(TeacherOffering).filter(TeacherOffering.offering_id == offering_id)
    if teacher:
        query = query.filter(TeacherOffering.teacher_id == teacher.id)

    assignment = query.first()
    if not assignment:
        raise HTTPException(status_code=404, detail="Course offering not found in your teaching portfolio")

    db.delete(assignment)
    db.commit()

    return {"message": "Course offering removed from teaching portfolio", "offering_id": offering_id}

@router.get("/offerings/{offering_id}/roster")
def get_offering_student_roster(
    offering_id: str,
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    offering = db.query(AcademicOffering).filter(AcademicOffering.id == offering_id).first()
    if not offering:
        raise HTTPException(status_code=404, detail="Offering not found")

    # 1. Direct enrollments (respecting 'removed' and 'pending' states!)
    all_enrollments = db.query(StudentEnrollment).filter(
        StudentEnrollment.offering_id == offering_id
    ).all()
    student_ids = {e.student_id for e in all_enrollments if e.status == "enrolled"}
    excluded_ids = {e.student_id for e in all_enrollments if e.status in ("removed", "pending")}
    pending_ids = [e.student_id for e in all_enrollments if e.status == "pending"]

    # 2. Union active students in the SAME branch, division & semester (skipping removed/pending)
    if offering.division:
        off_div_name = offering.division.division_name
        off_sem = offering.semester or offering.division.semester or 3
        matching_div_ids = [
            d.id for d in db.query(Division.id).filter(
                Division.branch_id == offering.division.branch_id,
                Division.division_name.ilike(off_div_name),
                Division.semester == off_sem
            ).all()
        ]
        if offering.division_id not in matching_div_ids:
            matching_div_ids.append(offering.division_id)
        div_students = db.query(Student).filter(
            Student.status == "active",
            Student.division_id.in_(matching_div_ids)
        ).all()
        for ds in div_students:
            if ds.id in excluded_ids:
                continue
            student_ids.add(ds.id)
            existing_enr = db.query(StudentEnrollment).filter(
                StudentEnrollment.student_id == ds.id,
                StudentEnrollment.offering_id == offering_id
            ).first()
            if not existing_enr:
                db.add(StudentEnrollment(
                    student_id=ds.id,
                    offering_id=offering_id,
                    status="enrolled"
                ))
    elif offering.division_id:
        div_students = db.query(Student).filter(
            Student.division_id == offering.division_id,
            Student.status == "active"
        ).all()
        for ds in div_students:
            if ds.id in excluded_ids:
                continue
            student_ids.add(ds.id)
            existing_enr = db.query(StudentEnrollment).filter(
                StudentEnrollment.student_id == ds.id,
                StudentEnrollment.offering_id == offering_id
            ).first()
            if not existing_enr:
                db.add(StudentEnrollment(
                    student_id=ds.id,
                    offering_id=offering_id,
                    status="enrolled"
                ))

    db.commit()

    students = db.query(Student).filter(
        Student.id.in_(list(student_ids)),
        Student.status == "active"
    ).order_by(Student.roll_number.asc(), Student.full_name.asc()).all()

    # Confirmed sessions for this offering
    confirmed_sessions = db.query(AttendanceSession).filter(
        AttendanceSession.offering_id == offering_id,
        AttendanceSession.status == "confirmed"
    ).all()
    session_ids = [s.id for s in confirmed_sessions]
    total_held = len(session_ids)

    roster_list = []
    at_risk_count = 0
    on_track_count = 0

    for s in students:
        if total_held > 0:
            attended = db.query(AttendanceRecord).filter(
                AttendanceRecord.session_id.in_(session_ids),
                AttendanceRecord.student_id == s.id,
                AttendanceRecord.status.in_(["present", "late"])
            ).count()
            pct = round((attended / total_held * 100), 1)
            is_at_risk = pct < 75.0
            if is_at_risk:
                at_risk_count += 1
            else:
                on_track_count += 1
        else:
            attended = 0
            pct = None
            is_at_risk = False

        has_face_enrolled = db.query(StudentFaceEmbedding.id).filter(
            StudentFaceEmbedding.student_id == s.id,
            StudentFaceEmbedding.active == True
        ).first() is not None
        is_claimed = not (s.profile and s.profile.email.lower().endswith("@pending.evolve.edu"))

        roster_list.append({
            "student_id": s.id,
            "urn": s.urn,
            "full_name": s.full_name,
            "roll_number": s.roll_number or "—",
            "total_classes": total_held,
            "attended_classes": attended,
            "attendance_percentage": pct,
            "is_at_risk": is_at_risk,
            "has_face_enrolled": has_face_enrolled,
            "is_claimed": is_claimed,
            "status": s.status
        })

    pending_students = []
    if pending_ids:
        p_rows = db.query(Student).filter(Student.id.in_(pending_ids), Student.status == "active").all()
        for ps in p_rows:
            pending_students.append({
                "student_id": ps.id,
                "urn": ps.urn,
                "full_name": ps.full_name,
                "roll_number": ps.roll_number or "—",
                "branch_code": ps.division.branch.branch_code if ps.division and ps.division.branch else "",
                "division_name": ps.division.division_name if ps.division else "",
                "semester": ps.semester,
                "has_face_enrolled": db.query(StudentFaceEmbedding.id).filter(
                    StudentFaceEmbedding.student_id == ps.id,
                    StudentFaceEmbedding.active == True
                ).first() is not None,
            })

    return {
        "offering_id": offering.id,
        "subject_code": offering.subject.subject_code if offering.subject else "",
        "subject_name": offering.subject.subject_name if offering.subject else "",
        "division_name": offering.division.division_name if offering.division else "",
        "semester": offering.semester,
        "total_classes_held": total_held,
        "total_students": len(roster_list),
        "at_risk_count": at_risk_count,
        "on_track_count": on_track_count,
        "students": roster_list,
        "pending_students": pending_students
    }

@router.post("/offerings/{offering_id}/students/{student_id}/approve")
def approve_pending_student(
    offering_id: str,
    student_id: str,
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    """Approves a pending student join request for an offering."""
    enr = db.query(StudentEnrollment).filter(
        StudentEnrollment.offering_id == offering_id,
        StudentEnrollment.student_id == student_id
    ).first()
    if not enr:
        raise HTTPException(status_code=404, detail="Enrollment request not found")
    enr.status = "enrolled"
    db.commit()
    return {"offering_id": offering_id, "student_id": student_id, "status": "enrolled"}

@router.post("/offerings/{offering_id}/students/approve-all")
def approve_all_pending_students(
    offering_id: str,
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    """Approves all pending join requests for an offering in one click."""
    updated = db.query(StudentEnrollment).filter(
        StudentEnrollment.offering_id == offering_id,
        StudentEnrollment.status == "pending"
    ).update({"status": "enrolled"}, synchronize_session=False)
    db.commit()
    return {"offering_id": offering_id, "approved_count": updated}

@router.delete("/offerings/{offering_id}/students/{student_id}")
def remove_student_from_offering(
    offering_id: str,
    student_id: str,
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    """Rejects a pending request or removes an enrolled student from an offering (sticky removal)."""
    enr = db.query(StudentEnrollment).filter(
        StudentEnrollment.offering_id == offering_id,
        StudentEnrollment.student_id == student_id
    ).first()
    if enr:
        enr.status = "removed"
    else:
        db.add(StudentEnrollment(
            student_id=student_id,
            offering_id=offering_id,
            status="removed"
        ))
    db.commit()
    return {"offering_id": offering_id, "student_id": student_id, "status": "removed"}

@router.get("/me/sessions", response_model=List[AttendanceSessionSummary])
def get_my_recent_sessions(
    current_user: Profile = Depends(require_roles(["teacher", "admin"])),
    db: Session = Depends(get_db)
):
    teacher = get_or_create_teacher(current_user, db)
    query = db.query(AttendanceSession)
    if teacher:
        query = query.filter(AttendanceSession.teacher_id == teacher.id)

    sessions = query.order_by(AttendanceSession.session_date.desc(), AttendanceSession.created_at.desc()).limit(20).all()

    results = []
    for s in sessions:
        offering = s.offering
        total = db.query(AttendanceRecord).filter(AttendanceRecord.session_id == s.id).count()
        present = db.query(AttendanceRecord).filter(
            AttendanceRecord.session_id == s.id,
            AttendanceRecord.status.in_(["present", "late"])
        ).count()
        absent = total - present

        results.append(AttendanceSessionSummary(
            id=s.id,
            offering_id=s.offering_id,
            subject_name=offering.subject.subject_name if offering and offering.subject else "",
            subject_code=offering.subject.subject_code if offering and offering.subject else "",
            division_name=offering.division.division_name if offering and offering.division else "",
            session_date=s.session_date,
            status=s.status,
            total_enrolled=total,
            present_count=present,
            absent_count=absent,
            confirmed_at=s.confirmed_at
        ))
    return results
