import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Follow-Up Agent | Collections workspace",
  description: "A review workspace for overdue invoices and customer replies.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body>{children}</body></html>;
}
