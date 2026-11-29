import { BRAND_MARK, BRAND_NAME } from '../config/brand';

export interface LogoProps {
  className?: string;
}

export function Logo({ className = 'h-7 w-auto' }: LogoProps) {
  return (
    <span className={`inline-flex items-center gap-1 whitespace-nowrap text-sm font-extrabold tracking-tight ${className}`}>
      <LogoMark className="h-full w-auto shrink-0" />
      <span>{BRAND_NAME}</span>
    </span>
  );
}

export function LogoMark({ className = 'h-8 w-8' }: LogoProps) {
  return (
    <svg viewBox="0 0 96 96" aria-hidden="true" className={className}>
      <use href={`${BRAND_MARK}#nib`} />
    </svg>
  );
}
