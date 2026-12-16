import type { Metadata } from "next";
import { AdminFrame } from "@/components/institution/AdminFrame";

export const metadata: Metadata = { title: "إدارة الموظفين | بيان" };
export default function MembersPage() { return <AdminFrame section="members"/>; }
