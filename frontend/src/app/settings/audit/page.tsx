import type { Metadata } from "next";
import { AdminFrame } from "@/components/institution/AdminFrame";

export const metadata: Metadata = { title: "سجل التدقيق | بيان" };
export default function AuditPage() { return <AdminFrame section="audit"/>; }
