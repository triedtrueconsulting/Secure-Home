/**
 * Vehicles page tests -- HIGH tier.
 *
 * Vehicle log rows, filters, spreadsheet link, keeping a vehicle, and the
 * menu entry that depends on the config.
 */

import type { Page } from "@playwright/test";
import { test, expect } from "../fixtures/frigate-test";
import { viewerProfile } from "../fixtures/mock-data/profile";

const CONFIG = { vehicle_recognition: { enabled: true } } as object;

const BASE = {
  camera: "front_door",
  label: "car",
  end_time: 1775487161,
  plate_score: 0.95,
  confidence: 0.85,
  infrared: false,
  trailer: "none",
  has_snapshot: true,
  has_clip: true,
  retain_indefinitely: false,
};

const VEHICLES = [
  {
    ...BASE,
    id: "3.0-stranger",
    start_time: 1775487131,
    status: "unfamiliar",
    known_name: null,
    plate: "XYZ789",
    color: "white",
    make: "Ford",
    model: "F-150",
    type: "pickup",
    trailer: "livestock",
  },
  {
    ...BASE,
    id: "2.0-worker",
    start_time: 1775480000,
    status: "known",
    known_name: "Farm truck",
    plate: "ABC123",
    color: "red",
    make: "Toyota",
    model: null,
    type: "pickup",
    confidence: 0.4,
  },
  {
    ...BASE,
    id: "1.0-night",
    start_time: 1775440000,
    status: "no_plate",
    known_name: null,
    plate: null,
    plate_score: null,
    color: null,
    make: null,
    model: null,
    type: "suv",
    confidence: 0,
    infrared: true,
  },
];

async function mockVehicles(page: Page, vehicles: object[] = VEHICLES) {
  const requests: URL[] = [];
  await page.route("**/api/vehicles?**", (route) => {
    const url = new URL(route.request().url());
    requests.push(url);
    const status = url.searchParams.get("status");
    return route.fulfill({
      json: vehicles.filter(
        (v) => status === "all" || (v as { status: string }).status === status,
      ),
    });
  });
  return requests;
}

test.describe("Vehicles @high @mobile", () => {
  test("shows plate, status and details for each vehicle", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({ config: CONFIG });
    await mockVehicles(frigateApp.page);
    await frigateApp.goto("/vehicles");

    const stranger = frigateApp.page.locator(
      '[data-vehicle-id="3.0-stranger"]',
    );
    await expect(stranger).toContainText("XYZ789");
    await expect(stranger).toContainText("Unfamiliar");
    await expect(stranger).toContainText("White Ford F-150");
    await expect(stranger).toContainText("Pickup · Livestock trailer");
    await expect(stranger).not.toContainText("guess");

    const worker = frigateApp.page.locator('[data-vehicle-id="2.0-worker"]');
    await expect(worker).toContainText("Farm truck");
    await expect(worker).toContainText("Make and model are a guess");

    const night = frigateApp.page.locator('[data-vehicle-id="1.0-night"]');
    await expect(night).toContainText("No plate read");
    await expect(night).toContainText("SUV");
    await expect(night).toContainText("Night vision, no color");
  });

  test("filters by status and search, and the download follows", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await frigateApp.installDefaults({ config: CONFIG });
    const requests = await mockVehicles(page);
    await frigateApp.goto("/vehicles");

    await page.getByRole("combobox", { name: "Filter by status" }).click();
    await page.getByRole("option", { name: "Unfamiliar" }).click();
    await expect(page.locator("[data-vehicle-id]")).toHaveCount(1);

    await page.getByRole("searchbox").fill("white ford");
    await expect
      .poll(() => requests.at(-1)?.searchParams.get("search"))
      .toBe("white ford");
    await expect(
      page.getByRole("link", { name: "Download spreadsheet" }),
    ).toHaveAttribute(
      "href",
      /vehicles\/export\.csv\?status=unfamiliar&search=white\+ford&timezone=/,
    );
  });

  test("keeps a vehicle", async ({ frigateApp }) => {
    const { page } = frigateApp;
    await frigateApp.installDefaults({ config: CONFIG });
    await mockVehicles(page);
    await page.route("**/api/events/*/retain", (route) =>
      route.fulfill({ json: { success: true } }),
    );
    await frigateApp.goto("/vehicles");

    const request = page.waitForRequest("**/api/events/3.0-stranger/retain");
    await page
      .locator('[data-vehicle-id="3.0-stranger"]')
      .getByRole("button", { name: "Keep this vehicle" })
      .click();
    expect((await request).method()).toBe("POST");
  });

  test("viewers cannot change what is kept", async ({ frigateApp }) => {
    await frigateApp.installDefaults({
      config: CONFIG,
      profile: viewerProfile(),
    });
    await mockVehicles(frigateApp.page);
    await frigateApp.goto("/vehicles");
    await expect(frigateApp.page.getByText("XYZ789")).toBeVisible();
    await expect(
      frigateApp.page.getByRole("button", { name: "Keep this vehicle" }),
    ).toHaveCount(0);
  });

  test("shows an empty log", async ({ frigateApp }) => {
    await frigateApp.installDefaults({ config: CONFIG });
    await mockVehicles(frigateApp.page, []);
    await frigateApp.goto("/vehicles");
    await expect(frigateApp.page.getByText("No vehicles found")).toBeVisible();
  });

  test("menu entry follows the config", async ({ frigateApp }) => {
    const { page } = frigateApp;
    await frigateApp.goto("/");
    await expect(page.locator('a[href="/review"]').first()).toBeVisible();
    await expect(page.locator('a[href="/vehicles"]')).toHaveCount(0);

    await frigateApp.installDefaults({ config: CONFIG });
    await frigateApp.goto("/");
    await expect(page.locator('a[href="/vehicles"]').first()).toBeVisible();
  });
});
