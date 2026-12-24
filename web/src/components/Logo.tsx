import { cn } from "@/lib/utils";

type LogoProps = {
  className?: string;
};
export default function Logo({ className }: LogoProps) {
  return (
    <svg
      viewBox="0 0 32 32"
      className={cn("fill-current text-primary", className)}
    >
      <path
        fillRule="evenodd"
        d="M16 1a15 15 0 1 0 0 30 15 15 0 0 0 0-30Zm0 7a4.6 4.6 0 0 1 2.2 8.64V24h-4.4v-7.36A4.6 4.6 0 0 1 16 8Z"
      />
    </svg>
  );
}
