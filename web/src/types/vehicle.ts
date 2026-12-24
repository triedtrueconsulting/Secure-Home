export const VEHICLE_STATUSES = ["known", "unfamiliar", "no_plate"] as const;

export type VehicleStatus = (typeof VEHICLE_STATUSES)[number];

export type Vehicle = {
  id: string;
  camera: string;
  label: string;
  start_time: number;
  end_time: number | null;
  status: VehicleStatus;
  known_name: string | null;
  plate: string | null;
  plate_score: number | null;
  color: string | null;
  make: string | null;
  model: string | null;
  type: string | null;
  trailer: "none" | "livestock" | "other" | null;
  confidence: number | null;
  infrared: boolean | null;
  has_snapshot: boolean;
  has_clip: boolean;
  retain_indefinitely: boolean;
};
