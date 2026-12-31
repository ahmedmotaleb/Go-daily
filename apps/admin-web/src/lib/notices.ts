/**
 * Post-action notices carried in the URL (`?notice=code`) for actions that
 * change the page layout, where an inline form message would disappear.
 */
export const NOTICES = {
  created: "تم الحفظ بنجاح.",
  assignment_created: "تم تسجيل التكليف.",
  assignment_ended: "تم إنهاء التكليف. يبقى محفوظًا في سجل التكليفات.",
  account_created: "تم إنشاء حساب تطبيق السائق. يسجل الدخول برقم هاتفه.",
  account_activated: "تم تفعيل حساب التطبيق.",
  account_deactivated: "تم إيقاف حساب التطبيق وإنهاء جلساته.",
  vehicle_activated: "تم تفعيل المركبة.",
  vehicle_deactivated: "تم إيقاف المركبة.",
  start: "بدأت الوردية.",
  closed_out: "تم تسجيل التقفيل نيابة عن السائق.",
  end: "انتهت الوردية وتم تحديث قراءة عداد المركبة.",
  cancel: "تم إلغاء الوردية.",
  odometer_correction: "تم تصحيح قراءات العداد وتسجيل السبب.",
  sessions: "بدأ تشغيل جديد.",
  session_ended: "انتهى التشغيل الحالي.",
  route_event_voided: "تم إلغاء الحدث وتسجيل السبب.",
  route_event_added: "تمت إضافة الحدث يدويًا وتسجيل السبب.",
  route_events_recomputed: "تمت إعادة احتساب أحداث المسار من نقاط GPS.",
  generated: "تم إنشاء الدورات المجدولة.",
  status_corrected: "تم تصحيح الحالة وتسجيل السبب.",
  record_updated: "تم حفظ التعديلات.",
  record_approve: "تم اعتماد السجل.",
  exceptions_run: "اكتمل الفحص. الحالات الجديدة تظهر في القائمة.",
  exceptions_run_partial: "اكتمل الفحص، لكن بعض القواعد لم تعمل. التفاصيل في آخر تشغيل.",
  exception_reviewed: "تم تسجيل المراجعة.",
  notifications_read: "تم تحديد كل التنبيهات كمقروءة.",
  notifications_generated: "تم تحديث التنبيهات من الحالة الحالية.",
  record_reject: "تم رفض السجل وإعادته للتعديل.",
  record_void: "تم إلغاء السجل وتسجيل السبب. يبقى محفوظًا في السجل.",
  record_correct: "تم إنشاء السجل المصحح وإلغاء الأصلي. السجلان محفوظان.",
  receipt_added: "تم تسجيل المبلغ المستلم.",
  receipt_voided: "تم إلغاء المقبوض.",
  ledger_added: "تمت إضافة القيد إلى حساب السائق.",
  ledger_voided: "تم إلغاء القيد وتسجيل السبب.",
  settlement_finalize: "تم اعتماد التسوية وترحيل المستحقات إلى حساب السائق.",
  settlement_recalculate: "تمت إعادة حساب التسوية.",
  settlement_void: "تم إلغاء التسوية وعكس قيد المستحقات.",
  settlement_review: "تمت مراجعة التسوية وتثبيت مدخلاتها؛ بانتظار الاعتماد.",
  settlement_reopen: "أُعيدت التسوية إلى مسودة.",
  settlement_adjust: "تم تسجيل التعديل اليدوي وسببه.",
  settlement_pay: "تم تسجيل الدفع في حساب السائق. لم يتم تحويل أي مبلغ من النظام.",
  settlements_generated: "تم إنشاء مسودات التسوية.",
  attachment_added: "تم رفع المرفق.",
  attachment_duplicate:
    "تم رفع المرفق. تنبيه: نفس الملف مرفوع من قبل على سجل آخر — مراجعة مطلوبة لاحتمال التكرار.",
  attachment_deleted: "تم حذف المرفق وتسجيل السبب.",
  schedule_saved: "تم حفظ جدول الصيانة.",
} as const;

export type NoticeCode = keyof typeof NOTICES;

export function withNotice(path: string, code: NoticeCode): string {
  const [base] = path.split("?");
  return `${base}?notice=${code}`;
}

/** Only allow returning to an internal detail page. */
export function safeReturnPath(value: unknown, fallback: string): string {
  return typeof value === "string" &&
    /^\/(vehicles|drivers|shifts|users)\/[0-9a-f-]{36}$/.test(value)
    ? value
    : fallback;
}
