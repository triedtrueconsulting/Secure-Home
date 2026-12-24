/**
 * This fork's own name is shown, in every language, and Frigate's stays only
 * where it means Frigate itself.
 */

import { test, expect } from "../fixtures/frigate-test";

test.describe("Product name @high @mobile", () => {
  test("replaces Frigate in titles", async ({ frigateApp }) => {
    await frigateApp.goto("/explore");
    await expect(frigateApp.page).toHaveTitle("Explore - Secure-Home");
  });

  test("replaces Frigate in translations that change its ending", async ({
    frigateApp,
  }) => {
    await frigateApp.page.addInitScript(() =>
      localStorage.setItem("frigate-ui-language", "fi"),
    );
    await frigateApp.goto("/explore");
    await expect(frigateApp.page).toHaveTitle(/Secure-Home/);
  });

  test("keeps the name of the Frigate+ service", async ({ frigateApp }) => {
    await frigateApp.goto("/settings?page=frigateplus");
    await expect(frigateApp.page.getByText(/Frigate\+/).first()).toBeVisible();
    await expect(frigateApp.page.getByText("Secure-Home+")).toHaveCount(0);
  });
});
