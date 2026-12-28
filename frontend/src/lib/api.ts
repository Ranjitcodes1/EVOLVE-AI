const RAW_API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000/api/v1";
const API_BASE = RAW_API_BASE.replace(/\/+$/, "");

export interface UserProfile {
  id: string;
  email: string;
  role: "student" | "teacher" | "admin";
  status: string;
  name: string;
  entity_id?: string;
}

export interface StudentProfile {
  id?: string;
  urn?: string;
  full_name?: string;
  email?: string;
  branch_code?: string;
  division_name?: string;
  semester?: number;
  academic_year?: string;
  roll_number?: string;
  institution?: string;
  has_face_enrolled?: boolean;
}

export interface TeacherOffering {
  offering_id: string;
  subject_code: string;
  subject_name: string;
  division_id: string;
  division_name: string;
  branch_code: string;
  department_name: string;
  academic_year: string;
  semester: number;
  enrolled_students_count: number;
  join_code?: string | null;
  join_code_locked?: boolean;
  require_approval?: boolean;
  pending_count?: number;
}

export interface AttendanceProposalItem {
  record_id?: string;
  student_id: string;
  urn: string;
  full_name: string;
  roll_number?: string;
  proposed_status: "present" | "absent" | "late" | "excused";
  similarity?: number | null;
  review_state: "accepted" | "needs_review" | "not_detected" | "corrected";
  marking_method: string;
  correction_reason?: string;
}

export interface SessionProposalsResponse {
  session_id: string;
  offering_id: string;
  subject_code: string;
  subject_name: string;
  division_name: string;
  session_date: string;
  status: string;
  summary: {
    total_enrolled: number;
    likely_matches: number;
    needs_review: number;
    not_detected: number;
    unidentified_faces: number;
    detected_faces_total?: number;
  };
  proposals: AttendanceProposalItem[];
}

export interface AttendanceSessionSummary {
  id: string;
  offering_id: string;
  subject_name: string;
  subject_code: string;
  division_name: string;
  session_date: string;
  status: string;
  total_enrolled: number;
  present_count: number;
  absent_count: number;
  confirmed_at?: string;
}

export interface OfferingRosterStudent {
  student_id: string;
  urn: string;
  full_name: string;
  roll_number: string;
  total_classes: number;
  attended_classes: number;
  attendance_percentage: number | null;
  is_at_risk: boolean;
  has_face_enrolled?: boolean;
  is_claimed?: boolean;
  status: string;
}

export interface CsvImportRow {
  row_number: number;
  urn: string;
  full_name: string;
  roll_number: string;
  branch_code: string;
  division_name: string;
  semester: number | string;
  subject_code: string;
  subject_name: string;
  status: "new_student" | "existing_student" | "already_enrolled" | "duplicate" | "invalid";
  note: string;
}

export interface CsvImportResult {
  mode: "preview" | "committed";
  total_rows: number;
  valid_count: number;
  new_students: number;
  existing_students: number;
  already_enrolled: number;
  duplicate_rows: number;
  invalid_rows: number;
  rows: CsvImportRow[];
}

export interface PendingRosterStudent {
  student_id: string;
  urn: string;
  full_name: string;
  roll_number: string;
  branch_code: string;
  division_name: string;
  semester: number;
  has_face_enrolled: boolean;
}

export interface OfferingRosterResponse {
  offering_id: string;
  subject_code: string;
  subject_name: string;
  division_name: string;
  semester: number;
  total_classes_held: number;
  total_students: number;
  at_risk_count: number;
  on_track_count: number;
  students: OfferingRosterStudent[];
  pending_students?: PendingRosterStudent[];
}

export interface StudentDashboardData {
  student_id: string;
  full_name: string;
  urn: string;
  division_name?: string;
  semester?: number;
  academic_year?: string;
  roll_number?: string;
  overall_percentage: number;
  total_classes: number;
  attended_classes: number;
  safe_missable_classes?: number;
  recovery_classes_needed?: number;
  subject_summaries: {
    subject_code: string;
    subject_name: string;
    total_classes: number;
    attended_classes: number;
    attendance_percentage: number;
    safe_missable_classes?: number;
    recovery_classes_needed?: number;
  }[];
  recent_records: {
    session_id: string;
    subject_code: string;
    subject_name: string;
    session_date: string;
    status: string;
    marking_method: string;
    review_state: string;
  }[];
}

export interface AuditLogItem {
  id: string;
  session_id: string;
  student_urn: string;
  student_name: string;
  actor_email: string;
  actor_role: string;
  old_status: string;
  new_status: string;
  reason: string;
  timestamp: string;
}

class ApiClient {
  public getRoleFromPath(): "teacher" | "student" | "admin" | null {
    if (typeof window === "undefined") return null;
    const path = window.location.pathname;
    if (path.startsWith("/teacher")) return "teacher";
    if (path.startsWith("/student")) return "student";
    if (path.startsWith("/admin")) return "admin";
    return null;
  }

  private getToken(): string | null {
    if (typeof window !== "undefined") {
      const role = this.getRoleFromPath();
      if (role) {
        const roleToken = localStorage.getItem(`snapclass_token_${role}`);
        if (roleToken) return roleToken;
      }
      return localStorage.getItem("snapclass_token");
    }
    return null;
  }

  private async request<T>(endpoint: string, options: RequestInit = {}): Promise<T> {
    const token = this.getToken();
    const headers: Record<string, string> = {
      ...(options.headers as Record<string, string>),
    };

    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }

    if (!(options.body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
    }

    const cleanBase = API_BASE.endsWith("/api/v1") ? API_BASE : `${API_BASE}/api/v1`;
    const cleanEndpoint = endpoint.startsWith("/") ? endpoint : `/${endpoint}`;
    const url = `${cleanBase}${cleanEndpoint}`;

    const res = await fetch(url, {
      ...options,
      headers,
    });

    if (!res.ok) {
      if (res.status === 401 || res.status === 403) {
        if (typeof window !== "undefined") {
          const role = this.getRoleFromPath();
          if (role) {
            localStorage.removeItem(`snapclass_token_${role}`);
            localStorage.removeItem(`snapclass_user_${role}`);
          }
          localStorage.removeItem("snapclass_token");
          localStorage.removeItem("snapclass_user");
          try {
            sessionStorage.removeItem("snapclass_student_cache");
          } catch {}
          if (!window.location.pathname.startsWith("/login") && window.location.pathname !== "/") {
            const redirectRole = role || (window.location.pathname.includes("teacher") ? "teacher" : "student");
            window.location.href = `/login?role=${redirectRole}&expired=1`;
          }
        }
      }
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(err.detail || "Request failed");
    }

    return res.json();
  }

  // Auth
  async login(email: string, password: string) {
    const res = await this.request<{
      access_token: string;
      role: string;
      email: string;
      name: string;
      profile_id: string;
      entity_id?: string;
    }>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
    if (typeof window !== "undefined") {
      const unifiedRole = (res.role === "faculty" || res.role === "teacher") ? "teacher" : res.role;
      localStorage.setItem(`snapclass_token_${unifiedRole}`, res.access_token);
      localStorage.setItem(`snapclass_user_${unifiedRole}`, JSON.stringify(res));
      localStorage.setItem("snapclass_token", res.access_token);
      localStorage.setItem("snapclass_user", JSON.stringify(res));
    }
    return res;
  }

  async getMe(): Promise<UserProfile> {
    return this.request<UserProfile>("/auth/me");
  }

  // Students
  async registerStudent(data: any) {
    return this.request("/students/register", {
      method: "POST",
      body: JSON.stringify(data),
    });
  }

  async enrollFace(formData: FormData) {
    return this.request("/students/face-enrollment", {
      method: "POST",
      body: formData,
    });
  }

  async getStudentProfile(): Promise<StudentProfile> {
    return this.request<StudentProfile>("/students/me");
  }

  async getStudentAttendance(): Promise<StudentDashboardData> {
    return this.request<StudentDashboardData>("/students/me/attendance");
  }

  async getJoinInfo(joinCode: string): Promise<{
    offering_id: string;
    join_code: string;
    subject_code: string;
    subject_name: string;
    branch_code: string;
    division_name: string;
    semester: number;
    teacher_name: string;
    join_code_locked: boolean;
    require_approval: boolean;
  }> {
    return this.request(`/students/join-info/${encodeURIComponent(joinCode.trim().toUpperCase())}`);
  }

  async joinClassByCode(joinCode: string): Promise<{
    status: string;
    message: string;
    offering_id: string;
    subject_code: string;
    subject_name: string;
    branch_code: string;
    division_name: string;
    semester: number;
    join_code: string;
  }> {
    return this.request("/students/join", {
      method: "POST",
      body: JSON.stringify({ join_code: joinCode }),
    });
  }

  // Teachers
  async registerTeacher(data: {
    email: string;
    password: string;
    faculty_id: string;
    full_name: string;
    department_name?: string;
    designation?: string;
    course_name?: string;
    branch_code?: string;
    subject_code?: string;
    subject_name?: string;
    division_name?: string;
    semester?: number;
    academic_year?: string;
  }) {
    return this.request("/teachers/register", {
      method: "POST",
      body: JSON.stringify(data),
    });
  }

  async createCustomOffering(data: {
    course_name?: string;
    branch_code?: string;
    subject_code: string;
    subject_name: string;
    division_name?: string;
    semester?: number;
    academic_year?: string;
  }): Promise<TeacherOffering> {
    return this.request<TeacherOffering>("/teachers/offerings/custom", {
      method: "POST",
      body: JSON.stringify(data),
    });
  }

  async getTeacherOfferings(): Promise<TeacherOffering[]> {
    return this.request<TeacherOffering[]>("/teachers/me/offerings");
  }

  async removeTeacherOffering(offeringId: string): Promise<{ message: string; offering_id: string }> {
    return this.request<{ message: string; offering_id: string }>(`/teachers/offerings/${offeringId}`, {
      method: "DELETE",
    });
  }

  async regenerateJoinCode(offeringId: string): Promise<{ offering_id: string; join_code: string }> {
    return this.request<{ offering_id: string; join_code: string }>(
      `/teachers/offerings/${offeringId}/join-code/regenerate`,
      { method: "POST" }
    );
  }

  async toggleJoinCodeLock(
    offeringId: string,
    locked: boolean
  ): Promise<{ offering_id: string; join_code_locked: boolean }> {
    return this.request<{ offering_id: string; join_code_locked: boolean }>(
      `/teachers/offerings/${offeringId}/join-code/lock`,
      {
        method: "PATCH",
        body: JSON.stringify({ locked }),
      }
    );
  }

  async toggleRequireApproval(
    offeringId: string,
    requireApproval: boolean
  ): Promise<{ offering_id: string; require_approval: boolean }> {
    return this.request<{ offering_id: string; require_approval: boolean }>(
      `/teachers/offerings/${offeringId}/join-code/approval`,
      {
        method: "PATCH",
        body: JSON.stringify({ require_approval: requireApproval }),
      }
    );
  }

  async approvePendingStudent(offeringId: string, studentId: string) {
    return this.request(`/teachers/offerings/${offeringId}/students/${studentId}/approve`, {
      method: "POST",
    });
  }

  async approveAllPendingStudents(offeringId: string): Promise<{ offering_id: string; approved_count: number }> {
    return this.request(`/teachers/offerings/${offeringId}/students/approve-all`, {
      method: "POST",
    });
  }

  async removeStudentFromOffering(offeringId: string, studentId: string) {
    return this.request(`/teachers/offerings/${offeringId}/students/${studentId}`, {
      method: "DELETE",
    });
  }

  async importRosterCsv(
    file: File,
    commit: boolean = false,
    defaults?: {
      subject_code?: string;
      subject_name?: string;
      branch_code?: string;
      division_name?: string;
      semester?: number;
    }
  ): Promise<CsvImportResult> {
    const formData = new FormData();
    formData.append("file", file);
    const params = new URLSearchParams({ commit: String(commit) });
    if (defaults?.subject_code) params.set("default_subject_code", defaults.subject_code);
    if (defaults?.subject_name) params.set("default_subject_name", defaults.subject_name);
    if (defaults?.branch_code) params.set("default_branch_code", defaults.branch_code);
    if (defaults?.division_name) params.set("default_division_name", defaults.division_name);
    if (defaults?.semester) params.set("default_semester", String(defaults.semester));
    return this.request<CsvImportResult>(`/teachers/offerings/import-csv?${params.toString()}`, {
      method: "POST",
      body: formData,
    });
  }

  getCsvTemplateUrl(): string {
    const cleanBase = API_BASE.endsWith("/api/v1") ? API_BASE : `${API_BASE}/api/v1`;
    return `${cleanBase}/teachers/offerings/csv-template`;
  }

  async getTeacherRecentSessions(): Promise<AttendanceSessionSummary[]> {
    return this.request<AttendanceSessionSummary[]>("/teachers/me/sessions");
  }

  async getOfferingRoster(offeringId: string): Promise<OfferingRosterResponse> {
    return this.request<OfferingRosterResponse>(`/teachers/offerings/${offeringId}/roster`);
  }

  // Attendance Sessions
  async createSession(offeringId: string, sessionDate?: string) {
    return this.request<{ session_id: string; offering_id: string; status: string }>("/attendance/sessions", {
      method: "POST",
      body: JSON.stringify({ offering_id: offeringId, session_date: sessionDate }),
    });
  }

  async uploadSessionAssets(sessionId: string, files: File[]) {
    const formData = new FormData();
    files.forEach((file) => formData.append("files", file));
    return this.request(`/attendance/sessions/${sessionId}/assets`, {
      method: "POST",
      body: formData,
    });
  }

  async processRecognition(sessionId: string): Promise<{ task_id: string; session_id: string; status: string }> {
    return this.request(`/attendance/sessions/${sessionId}/process`, {
      method: "POST",
    });
  }

  async getSessionStatus(sessionId: string): Promise<{
    session_status: string;
    task_status: string;
    stage: string;
    progress_pct: number;
    faces_detected?: number;
    error?: string | null;
  }> {
    return this.request(`/attendance/sessions/${sessionId}/status`);
  }

  async getProposals(sessionId: string): Promise<SessionProposalsResponse> {
    return this.request<SessionProposalsResponse>(`/attendance/sessions/${sessionId}/proposals`);
  }

  async updateRecords(sessionId: string, updates: { student_id: string; status: string; reason: string }[]) {
    return this.request(`/attendance/sessions/${sessionId}/records`, {
      method: "PATCH",
      body: JSON.stringify({ updates }),
    });
  }

  async confirmSession(sessionId: string) {
    return this.request(`/attendance/sessions/${sessionId}/confirm`, {
      method: "POST",
    });
  }

  getExportUrl(sessionId: string) {
    return `${API_BASE}/attendance/sessions/${sessionId}/export`;
  }

  async downloadSessionCsv(sessionId: string): Promise<void> {
    const token = this.getToken();
    const cleanBase = API_BASE.endsWith("/api/v1") ? API_BASE : `${API_BASE}/api/v1`;
    const res = await fetch(`${cleanBase}/attendance/sessions/${sessionId}/export`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) {
      throw new Error("Failed to export attendance CSV");
    }
    const blob = await res.blob();
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `attendance_${sessionId.slice(0, 8)}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.URL.revokeObjectURL(url);
  }

  // Admin
  async getAuditLogs(limit: number = 50): Promise<AuditLogItem[]> {
    return this.request<AuditLogItem[]>(`/admin/audit?limit=${limit}`);
  }

  async getAdminStats() {
    return this.request("/admin/stats");
  }
}

export const api = new ApiClient();

