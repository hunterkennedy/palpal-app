'use client';

import { usePathname } from 'next/navigation';

export default function SkipLink() {
  const pathname = usePathname();
  if (pathname?.startsWith('/admin')) return null;

  return (
    <a href="#main-content" className="skip-link">
      Skip to main content
    </a>
  );
}
