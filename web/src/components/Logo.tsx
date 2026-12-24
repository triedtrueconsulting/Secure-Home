import { cn } from "@/lib/utils";

type LogoProps = {
  className?: string;
};
export default function Logo({ className }: LogoProps) {
  return (
    <svg
      viewBox="0 0 64 64"
      className={cn("fill-none stroke-current", className)}
      strokeWidth={7.5}
    >
      <path d="M4 28 32 9 60 28" />
      <path d="M18 31V59M46 31V59M18 45H46" />
    </svg>
  );
}
