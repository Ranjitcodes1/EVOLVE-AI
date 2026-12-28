"use client";

import { use, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import {
  BookOpen,
  ShieldCheck,
  Lock,
  CheckCircle2,
  AlertCircle,
  ArrowRight,
  UserCheck,
} from "lucide-react";

interface JoinInfo {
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
}

export default function JoinClassPage({ params }: { params: Promise<{ code: string }> }) {
  const { code: rawCode } = use(params);
  const code = decodeURIComponent(rawCode || "").trim().toUpperCase();
  const router = useRouter();
  const { user, isLoading } = useAuth();

  const [info, setInfo] = useState<JoinInfo | null>(null);
  const [loadingInfo, setLoadingInfo] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [joining, setJoining] = useState(false);
  const [resultMsg, setResultMsg] = useState<{ status: string; text: string } | null>(null);

  useEffect(() => {
    if (!code) return;
    try {
      sessionStorage.setItem("snapclass_pending_join", code);
    } catch {}
    api
      .getJoinInfo(code)
      .then((res) => {
        setInfo(res);
        setError(null);
      })
      .catch((err: any) => {
        setError(err.message || "Invalid or expired class join code.");
      })
      .finally(() => setLoadingInfo(false));
  }, [code]);

  const handleConfirmJoin = async () => {
    if (!info) return;
    setJoining(true);
    setError(null);
    try {
      const res = await api.joinClassByCode(info.join_code);
      try {
        sessionStorage.removeItem("snapclass_pending_join");
      } catch {}
      setResultMsg({ status: res.status, text: res.message });
    } catch (err: any) {
      setError(err.message || "Could not join class.");
    } finally {
      setJoining(false);
    }
  };

  return (
    <main className="min-h-screen bg-slate-50 flex flex-col items-center justify-center p-4">
      <div className="max-w-md w-full bg-white rounded-2xl border-2 border-slate-900 shadow-[5px_5px_0_#0d0d0d] p-6 sm:p-7 space-y-5">
        <div className="flex items-center justify-between">
          <span className="text-xl font-black font-mono uppercase tracking-tight text-slate-900">
            EVOLVE
          </span>
          <span className="px-2.5 py-0.5 rounded-full bg-amber-100 border-2 border-slate-900 text-[10px] font-black uppercase tracking-wider">
            Class Invite
          </span>
        </div>

        {loadingInfo ? (
          <div className="py-8 text-center text-xs font-bold text-slate-500 animate-pulse">
            Looking up class details for <span className="font-mono">{code}</span>...
          </div>
        ) : error && !info ? (
          <div className="p-4 rounded-xl bg-red-50 border-2 border-slate-900 text-red-900 space-y-3 text-center">
            <AlertCircle className="h-7 w-7 text-red-600 mx-auto" />
            <p className="text-sm font-black">{error}</p>
            <Link
              href="/"
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl border-2 border-slate-900 bg-white text-xs font-black"
            >
              Back to Home →
            </Link>
          </div>
        ) : info ? (
          <>
            <div className="p-4 rounded-xl bg-amber-50 border-2 border-slate-900 space-y-2">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <span className="font-mono font-black text-xs px-2 py-0.5 rounded bg-white border border-slate-900">
                  {info.subject_code}
                </span>
                <span className="text-[11px] font-bold text-slate-700">
                  {info.branch_code} • Div {info.division_name} • Sem {info.semester}
                </span>
              </div>
              <h1 className="text-lg font-black text-slate-900 leading-snug">
                {info.subject_name}
              </h1>
              <p className="text-xs font-bold text-slate-600 flex items-center gap-1.5">
                <UserCheck className="h-3.5 w-3.5 text-amber-700" />
                Faculty: {info.teacher_name}
              </p>
              <div className="flex items-center gap-2 pt-1 flex-wrap">
                {info.join_code_locked && (
                  <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-rose-100 border border-rose-300 text-[10px] font-black text-rose-800">
                    <Lock className="w-3 h-3" /> Enrollment Locked
                  </span>
                )}
                {info.require_approval && !info.join_code_locked && (
                  <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-blue-100 border border-blue-300 text-[10px] font-black text-blue-800">
                    <ShieldCheck className="w-3 h-3" /> Faculty Approval Required
                  </span>
                )}
              </div>
            </div>

            {error && (
              <div className="p-3 rounded-xl bg-red-100 border-2 border-slate-900 text-red-900 text-xs font-bold">
                {error}
              </div>
            )}

            {resultMsg ? (
              <div className="p-4 rounded-xl bg-emerald-50 border-2 border-slate-900 space-y-3 text-center">
                <CheckCircle2 className="h-8 w-8 text-emerald-600 mx-auto" />
                <p className="text-sm font-black text-slate-900">{resultMsg.text}</p>
                <button
                  type="button"
                  onClick={() => router.push("/student")}
                  className="w-full py-2.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white text-xs font-black uppercase tracking-wider border-2 border-slate-900 shadow-[2px_2px_0_#0d0d0d]"
                >
                  Open Student Portal →
                </button>
              </div>
            ) : info.join_code_locked ? (
              <div className="text-center space-y-3">
                <p className="text-xs font-bold text-rose-700">
                  The faculty member has locked enrollment for this class. Contact your teacher to join.
                </p>
                <Link
                  href="/student"
                  className="inline-flex items-center justify-center w-full py-2.5 rounded-xl border-2 border-slate-900 bg-white text-xs font-black"
                >
                  Go to Student Portal
                </Link>
              </div>
            ) : !isLoading && user && user.role === "student" ? (
              <button
                type="button"
                disabled={joining}
                onClick={handleConfirmJoin}
                className="w-full py-3 rounded-xl bg-rose-500 hover:bg-rose-600 disabled:opacity-60 text-white text-xs font-black uppercase tracking-wider border-2 border-slate-900 shadow-[3px_3px_0_#0d0d0d] flex items-center justify-center gap-2 transition active:translate-y-0.5"
              >
                <BookOpen className="h-4 w-4" />
                <span>
                  {joining
                    ? "Submitting..."
                    : info.require_approval
                    ? "Request to Join Class"
                    : "Confirm & Join Class"}
                </span>
                <ArrowRight className="h-4 w-4" />
              </button>
            ) : !isLoading && user && user.role !== "student" ? (
              <p className="text-xs font-bold text-amber-800 bg-amber-50 border border-amber-300 p-3 rounded-xl text-center">
                You are signed in as <strong>{user.role}</strong>. Please sign in with a student account to join this class.
              </p>
            ) : (
              <div className="space-y-2.5">
                <p className="text-xs font-bold text-slate-600 text-center">
                  Sign in or create your student account to complete joining <strong>{info.subject_code}</strong>:
                </p>
                <Link
                  href={`/login?role=student&join=${encodeURIComponent(info.join_code)}`}
                  className="w-full py-2.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white text-xs font-black uppercase tracking-wider border-2 border-slate-900 shadow-[2px_2px_0_#0d0d0d] flex items-center justify-center gap-1.5"
                >
                  <span>Sign In to Join</span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </Link>
                <Link
                  href={`/register?join=${encodeURIComponent(info.join_code)}`}
                  className="w-full py-2.5 rounded-xl bg-rose-500 hover:bg-rose-600 text-white text-xs font-black uppercase tracking-wider border-2 border-slate-900 shadow-[2px_2px_0_#0d0d0d] flex items-center justify-center gap-1.5"
                >
                  <span>New Student? Register & Join</span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </Link>
              </div>
            )}
          </>
        ) : null}
      </div>
    </main>
  );
}
