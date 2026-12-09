import type { Metadata } from 'next';
import './globals.css';

export const metadata: Metadata = {
  title: 'invoicelens',
  description: 'Invoice extraction with validation and human review',
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
