import { baseUrl } from "@/api/baseUrl";
import { CameraNameLabel } from "@/components/camera/FriendlyNameLabel";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import Heading from "@/components/ui/heading";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Toaster } from "@/components/ui/sonner";
import {
  useFormattedTimestamp,
  useTimeFormat,
  useTimezone,
} from "@/hooks/use-date-utils";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { cn } from "@/lib/utils";
import { FrigateConfig } from "@/types/frigateConfig";
import { Vehicle, VEHICLE_STATUSES, VehicleStatus } from "@/types/vehicle";
import axios from "axios";
import { debounce } from "lodash";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { FaDownload } from "react-icons/fa";
import { LuStar } from "react-icons/lu";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import useSWR from "swr";
import useSWRInfinite from "swr/infinite";

const PAGE_SIZE = 50;
const REFRESH_INTERVAL_MS = 30000;

// below this the make and model are marked as a guess
const CONFIDENT_SCORE = 0.7;

export default function Vehicles() {
  const { t } = useTranslation(["views/vehicles"]);
  const isAdmin = useIsAdmin();
  const { data: config } = useSWR<FrigateConfig>("config", {
    revalidateOnFocus: false,
  });
  const timezone = useTimezone(config);

  useEffect(() => {
    document.title = t("documentTitle");
  }, [t]);

  // filters

  const [status, setStatus] = useState<VehicleStatus | "all">("all");
  const [searchText, setSearchText] = useState("");
  const [search, setSearch] = useState("");

  const updateSearch = useMemo(() => debounce(setSearch, 300), []);
  useEffect(() => () => updateSearch.cancel(), [updateSearch]);

  // data

  const { data, error, size, setSize, isValidating, mutate } = useSWRInfinite<
    Vehicle[]
  >(
    (index: number, previous: Vehicle[] | null) => {
      if (previous && previous.length < PAGE_SIZE) {
        return null;
      }

      return [
        "vehicles",
        {
          status,
          search,
          limit: PAGE_SIZE,
          ...(index > 0 && previous
            ? { before: previous[previous.length - 1].start_time }
            : {}),
        },
      ];
    },
    { refreshInterval: REFRESH_INTERVAL_MS },
  );

  const vehicles = useMemo(() => data?.flat() ?? [], [data]);
  const hasMore = data?.[data.length - 1]?.length === PAGE_SIZE;
  const isLoadingMore = isValidating && size > (data?.length ?? 0);

  const downloadUrl = useMemo(() => {
    const params = new URLSearchParams({ status, search });

    if (timezone) {
      params.set("timezone", timezone);
    }

    return `${baseUrl}api/vehicles/export.csv?${params}`;
  }, [status, search, timezone]);

  const toggleKeep = useCallback(
    async (vehicle: Vehicle) => {
      const url = `events/${vehicle.id}/retain`;

      try {
        if (vehicle.retain_indefinitely) {
          await axios.delete(url);
        } else {
          await axios.post(url);
        }
      } catch {
        toast.error(t("keepFailed"), { position: "top-center" });
        return;
      }

      mutate();
    },
    [mutate, t],
  );

  return (
    <div className="flex size-full flex-col gap-3 overflow-hidden p-2 md:p-4">
      <Toaster closeButton />
      <Heading as="h3" className="mb-0">
        {t("title")}
      </Heading>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          className="text-md w-full md:w-96"
          type="search"
          aria-label={t("search")}
          placeholder={t("search")}
          maxLength={100}
          value={searchText}
          onChange={(e) => {
            setSearchText(e.target.value);
            updateSearch(e.target.value.trim());
          }}
        />
        <Select
          value={status}
          onValueChange={(value) => setStatus(value as VehicleStatus | "all")}
        >
          <SelectTrigger className="w-40" aria-label={t("status.label")}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t("status.all")}</SelectItem>
            {VEHICLE_STATUSES.map((value) => (
              <SelectItem key={value} value={value}>
                {t(`status.${value}`)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button asChild>
          <a href={downloadUrl} download aria-label={t("download")}>
            <FaDownload className="text-secondary-foreground md:mr-2" />
            <span className="hidden md:inline">{t("download")}</span>
          </a>
        </Button>
      </div>
      <div className="scrollbar-container flex-1 overflow-y-auto">
        {!data && !error && <ActivityIndicator className="h-40" />}
        {!data && error && (
          <p className="p-8 text-center text-danger">{t("error")}</p>
        )}
        {data && vehicles.length === 0 && (
          <p className="p-8 text-center text-secondary-foreground">
            {t("empty")}
          </p>
        )}
        <ul className="divide-y divide-secondary">
          {vehicles.map((vehicle) => (
            <VehicleRow
              key={vehicle.id}
              vehicle={vehicle}
              timezone={timezone}
              onToggleKeep={isAdmin ? toggleKeep : undefined}
            />
          ))}
        </ul>
        {hasMore && (
          <div className="flex justify-center p-4">
            <Button disabled={isLoadingMore} onClick={() => setSize(size + 1)}>
              {t("loadMore")}
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}

type VehicleRowProps = {
  vehicle: Vehicle;
  timezone?: string;
  onToggleKeep?: (vehicle: Vehicle) => void;
};
function VehicleRow({ vehicle, timezone, onToggleKeep }: VehicleRowProps) {
  const { t } = useTranslation(["views/vehicles", "common"]);
  const timeFormat = useTimeFormat(
    useSWR<FrigateConfig>("config", { revalidateOnFocus: false }).data,
  );
  const time = useFormattedTimestamp(
    vehicle.start_time,
    t(`time.formattedTimestampMonthDayYearHourMinute.${timeFormat}`, {
      ns: "common",
    }),
    timezone,
  );

  const makeAndModel = [vehicle.make, vehicle.model].filter(Boolean).join(" ");
  const summary = [
    vehicle.color && t(`color.${vehicle.color}`),
    makeAndModel || (vehicle.type && t(`type.${vehicle.type}`)),
  ]
    .filter(Boolean)
    .join(" ");
  const hasTrailer =
    vehicle.trailer === "livestock" || vehicle.trailer === "other";
  const notes = [
    makeAndModel && vehicle.type && t(`type.${vehicle.type}`),
    hasTrailer && t(`trailer.${vehicle.trailer}`),
    makeAndModel &&
      (vehicle.confidence ?? 0) < CONFIDENT_SCORE &&
      t("lowConfidence"),
    vehicle.infrared && t("infrared"),
  ].filter(Boolean);

  return (
    <li className="flex items-center gap-3 py-2" data-vehicle-id={vehicle.id}>
      <Link
        className="shrink-0"
        to={`/explore?event_id=${vehicle.id}`}
        aria-label={t("viewDetails")}
      >
        <img
          className="size-20 rounded-lg bg-secondary object-cover md:size-24"
          src={`${baseUrl}api/events/${vehicle.id}/thumbnail.webp`}
          loading="lazy"
          alt=""
        />
      </Link>
      <div className="grid min-w-0 flex-1 gap-x-4 gap-y-1 md:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)_minmax(0,1fr)] md:items-center">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={cn(
              vehicle.plate
                ? "font-mono text-lg text-primary"
                : "text-sm text-secondary-foreground",
            )}
          >
            {vehicle.plate ?? t("noPlate")}
          </span>
          {vehicle.status !== "no_plate" && (
            <Badge
              variant={vehicle.status === "known" ? "secondary" : "destructive"}
              className={cn(vehicle.status === "unfamiliar" && "text-white")}
            >
              {vehicle.known_name ?? t(`status.${vehicle.status}`)}
            </Badge>
          )}
        </div>
        <div className="min-w-0 text-sm">
          <div
            className={summary ? "text-primary" : "text-secondary-foreground"}
          >
            {summary || t("noDetails")}
          </div>
          {notes.length > 0 && (
            <div className="text-secondary-foreground">{notes.join(" · ")}</div>
          )}
        </div>
        <div className="text-sm text-secondary-foreground">
          <div>{time}</div>
          <CameraNameLabel
            className="smart-capitalize"
            camera={vehicle.camera}
          />
        </div>
      </div>
      {onToggleKeep && (
        <Button
          variant="ghost"
          size="icon"
          className="size-11 shrink-0"
          aria-pressed={vehicle.retain_indefinitely}
          aria-label={t(vehicle.retain_indefinitely ? "stopKeeping" : "keep")}
          title={t(vehicle.retain_indefinitely ? "stopKeeping" : "keep")}
          onClick={() => onToggleKeep(vehicle)}
        >
          <LuStar
            className={cn(
              "size-5",
              vehicle.retain_indefinitely
                ? "fill-selected text-selected"
                : "text-secondary-foreground",
            )}
          />
        </Button>
      )}
    </li>
  );
}
