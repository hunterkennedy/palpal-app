"use client";

import React from 'react';

interface LoadingSkeletonProps {
  className?: string;
  variant?: 'card' | 'text' | 'circle' | 'button';
  width?: string;
  height?: string;
  count?: number;
}

export default function LoadingSkeleton({
  className = '',
  variant = 'text',
  width,
  height,
  count = 1
}: LoadingSkeletonProps) {
  const baseClasses = "animate-pulse";
  const backgroundStyle = { backgroundColor: 'var(--surface-secondary)' };

  const getVariantClasses = () => {
    switch (variant) {
      case 'card':
        return 'rounded-2xl h-48 w-full';
      case 'circle':
        return 'rounded-full w-10 h-10';
      case 'button':
        return 'rounded-full h-10 w-24';
      case 'text':
      default:
        return 'rounded h-4 w-full';
    }
  };

  const style = {
    ...backgroundStyle,
    ...(width && { width }),
    ...(height && { height })
  };

  return (
    <>
      {Array.from({ length: count }).map((_, index) => (
        <div
          key={index}
          className={`${baseClasses} ${getVariantClasses()} ${className}`}
          style={style}
        />
      ))}
    </>
  );
}

export function SearchResultsSkeleton() {
  return (
    <div className="space-y-4" aria-hidden="true">
      {Array.from({ length: 5 }).map((_, index) => (
        <div key={index} className="card-primary p-6">
          <div className="flex gap-4">
            <LoadingSkeleton variant="circle" width="60px" height="60px" />
            <div className="flex-1 space-y-3">
              <LoadingSkeleton width="60%" />
              <LoadingSkeleton width="40%" />
              <LoadingSkeleton width="80%" />
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}
