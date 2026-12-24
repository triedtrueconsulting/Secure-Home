import { useId } from "react";
import { cn } from "@/lib/utils";

type LogoProps = {
  className?: string;
};
export default function Logo({ className }: LogoProps) {
  // ids must differ, or a hidden logo takes the colors away from the others
  const id = useId();

  return (
    <svg viewBox="0 0 96 96" className={cn(className)}>
      <defs>
        <linearGradient id={`${id}-left`} x1=".1" y1="0" x2=".7" y2="1">
          <stop stopColor="#fdf0d8" />
          <stop offset=".5" stopColor="#e6c08a" />
          <stop offset="1" stopColor="#c2914f" />
        </linearGradient>
        <linearGradient id={`${id}-right`} x1=".2" y1="0" x2=".6" y2="1">
          <stop stopColor="#c7965a" />
          <stop offset=".55" stopColor="#94673a" />
          <stop offset="1" stopColor="#6f4a28" />
        </linearGradient>
      </defs>
      <path
        fill={`url(#${id}-left)`}
        d="M48 3 9 25.6V56C9 74.5 25.5 86.5 48 94V58.5H36.5V77.3L25.5 69.8V34.3L36.5 27.9V47.5H48Z"
      />
      <path
        fill={`url(#${id}-right)`}
        d="M48 3 87 25.6V56C87 74.5 70.5 86.5 48 94V58.5H59.5V77.3L70.5 69.8V34.3L59.5 27.9V47.5H48Z"
      />
    </svg>
  );
}
