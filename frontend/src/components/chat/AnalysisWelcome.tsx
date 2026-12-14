"use client";

import React from "react";
import { ArrowLeft, BarChart3, BookOpenCheck, FileText, WalletCards } from "lucide-react";

const WORKFLOWS = [
  {
    title: "مقارنة البرامج",
    description: "قارن أعداد الطلاب بين البرامج واعرض النتائج بالأعمدة.",
    question: "قارن أعداد الطلاب المسجلين بين البرامج واعرض مخطط أعمدة",
    icon: BarChart3,
    number: "01",
  },
  {
    title: "التحليل المالي",
    description: "استكشف إجمالي الرسوم والمتأخرات وتوزيعها.",
    question: "حلل مبالغ الرسوم المتأخرة للطلاب واكتشف القيم الشاذة",
    icon: WalletCards,
    number: "02",
  },
  {
    title: "اللوائح والسياسات",
    description: "اطلع على الشروط والإجراءات مع مراجعها المسترجعة.",
    question: "ما شروط القبول والتسجيل للطلاب المستجدين؟",
    icon: BookOpenCheck,
    number: "03",
  },
  {
    title: "إعداد تقرير",
    description: "اجمع المقارنات والمؤشرات والجداول في تقرير واحد.",
    question: "أعد تقريرًا عن مقارنة أعداد الطلاب المسجلين حسب البرنامج مع رسم بياني",
    icon: FileText,
    number: "04",
  },
];

export function AnalysisWelcome({ onSelect, disabled = false }: {
  onSelect: (question: string) => void; disabled?: boolean;
}) {
  return <section className="ba-welcome" dir="rtl" aria-label="مساحة العمل التحليلية">
    <div className="ba-welcome-banner">
      <div className="ba-welcome-copy">
        <div className="ba-welcome-kicker"><span/> بيان <span className="ba-welcome-slash">/</span> مساحة العمل</div>
        <h2>بيانات أوضح.<br/>قرارات أفضل.</h2>
        <p>استعلم عن بيانات الجامعة، قارن المؤشرات، واسترجع اللوائح في مكان واحد.</p>
      </div>
      <svg className="ba-welcome-art" viewBox="0 0 270 180" aria-hidden="true">
        <g fill="none" stroke="#d0eef0" strokeOpacity=".14">
          <path d="M20 22H250 M20 57H250 M20 92H250 M20 127H250 M20 162H250"/>
          <path d="M35 22V162 M80 22V162 M125 22V162 M170 22V162 M215 22V162"/>
        </g>
        <g fill="#54c6ce" opacity=".38">
          <rect x="35" y="106" width="27" height="56" rx="3"/>
          <rect x="80" y="83" width="27" height="79" rx="3"/>
          <rect x="125" y="96" width="27" height="66" rx="3"/>
          <rect x="170" y="52" width="27" height="110" rx="3"/>
          <rect x="215" y="31" width="27" height="131" rx="3"/>
        </g>
        <path d="M48 91 94 66 138 78 183 38 228 16" fill="none"
          stroke="#9ee4e8" strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round"/>
        <g fill="#aee9eb">
          <circle cx="48" cy="91" r="3.5"/><circle cx="94" cy="66" r="3.5"/>
          <circle cx="138" cy="78" r="3.5"/><circle cx="183" cy="38" r="3.5"/>
          <circle cx="228" cy="16" r="3.5"/>
        </g>
      </svg>
    </div>
    <div className="ba-welcome-section">
      <div className="ba-welcome-heading">
        <h3>ابدأ من مهمة</h3><span>اختر مثالًا أو اكتب سؤالك أدناه</span>
      </div>
      <div className="ba-workflow-grid">
        {WORKFLOWS.map(({ title, description, question, icon: Icon, number }) =>
          <button key={number} type="button" className="ba-workflow" disabled={disabled}
            onClick={() => onSelect(question)}>
            <span className="ba-workflow-top">
              <Icon size={20} aria-hidden="true"/>
              <span>{number}</span>
            </span>
            <span className="ba-workflow-title">{title}</span>
            <span className="ba-workflow-description">{description}</span>
            <span className="ba-workflow-action">استخدم المثال <ArrowLeft size={15} aria-hidden="true"/></span>
          </button>
        )}
      </div>
    </div>
    <p className="ba-welcome-foot">تعتمد النتائج على البيانات والأدلة المتوفرة؛ تظهر حدود التغطية داخل الإجابة.</p>
  </section>;
}
