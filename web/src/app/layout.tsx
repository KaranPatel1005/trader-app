import type { Metadata } from "next";
import DisclaimerFooter from "@/components/DisclaimerFooter";
import { SessionProvider } from "@/lib/session";
import "./globals.css";

export const metadata: Metadata = {
  title: "Trader School",
  description: "Practice trading with practice money. Education only.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <SessionProvider>{children}</SessionProvider>
        <DisclaimerFooter />
      </body>
    </html>
  );
}
