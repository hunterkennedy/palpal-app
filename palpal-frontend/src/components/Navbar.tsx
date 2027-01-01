import Link from 'next/link';
import Image from 'next/image';
import { Search, Heart, Info } from 'lucide-react';

interface NavbarProps {
  currentPage: string;
}

export default function Navbar({ currentPage }: NavbarProps) {
  const getButtonClasses = (page: string) => {
    const isActive = currentPage === page;
    return isActive ? 'btn-selected' : 'btn-secondary';
  };

  return (
    <div className="flex items-center justify-center px-4 mt-6 mb-0 max-w-6xl mx-auto">
      {/* Navigation */}
      <nav aria-label="Primary" className="flex items-center gap-1 md:gap-2">
        {/* Desktop Layout */}
        <div className="hidden md:flex items-center gap-2">
          <Link href="/" aria-current={currentPage === 'search' ? 'page' : undefined} className={`${getButtonClasses('search')} btn-nav`}>
            <Search className="w-4 h-4" aria-hidden="true" />
            Search
          </Link>
          <Link href="/saved" aria-current={currentPage === 'saved' ? 'page' : undefined} className={`${getButtonClasses('saved')} btn-nav`}>
            <Heart className="w-4 h-4" aria-hidden="true" />
            Saved
          </Link>
          <Link href="/about" aria-current={currentPage === 'about' ? 'page' : undefined} className={`${getButtonClasses('about')} btn-nav`}>
            <Info className="w-4 h-4" aria-hidden="true" />
            About
          </Link>
          <a
            href="https://ko-fi.com/hunterkennedysoftware"
            target="_blank"
            rel="noopener noreferrer"
            className="btn-secondary btn-nav"
            aria-label="Support on Ko-fi (opens in a new tab)"
          >
            <Image src="/kofi_symbol.png" alt="" width={321} height={258} className="h-4 w-auto" />
            Ko-fi
          </a>
        </div>

        {/* Mobile Layout - Icon Only */}
        <div className="md:hidden flex items-center gap-1">
          <Link href="/" aria-current={currentPage === 'search' ? 'page' : undefined} className={`${getButtonClasses('search')} btn-icon`} aria-label="Search">
            <Search className="w-4 h-4" aria-hidden="true" />
          </Link>
          <Link href="/saved" aria-current={currentPage === 'saved' ? 'page' : undefined} className={`${getButtonClasses('saved')} btn-icon`} aria-label="Saved">
            <Heart className="w-4 h-4" aria-hidden="true" />
          </Link>
          <Link href="/about" aria-current={currentPage === 'about' ? 'page' : undefined} className={`${getButtonClasses('about')} btn-icon`} aria-label="About">
            <Info className="w-4 h-4" aria-hidden="true" />
          </Link>
          <a
            href="https://ko-fi.com/hunterkennedysoftware"
            target="_blank"
            rel="noopener noreferrer"
            className="btn-secondary btn-icon"
            aria-label="Support on Ko-fi (opens in a new tab)"
          >
            <Image src="/kofi_symbol.png" alt="" width={321} height={258} className="h-4 w-auto" />
          </a>
        </div>
      </nav>
    </div>
  );
}
