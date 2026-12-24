import { forwardRef } from "react";
import { LuImageUp } from "react-icons/lu";
import { cn } from "@/lib/utils";

type FrigatePlusIconProps = {
  className?: string;
  onClick?: () => void;
};

const FrigatePlusIcon = forwardRef<HTMLDivElement, FrigatePlusIconProps>(
  ({ className, onClick }, ref) => {
    return (
      <div
        ref={ref}
        className={cn("relative flex items-center", className)}
        onClick={onClick}
      >
        <LuImageUp className="size-full" />
      </div>
    );
  },
);

export default FrigatePlusIcon;
