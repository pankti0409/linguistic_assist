import { chromium } from "@playwright/test";
import { resolve } from "node:path";

const browser = await chromium.launch({
  channel: process.env.PLAYWRIGHT_CHANNEL || "chrome",
  headless: true,
});

try {
  const page = await browser.newPage({
    viewport: { width: 1024, height: 1024 },
    deviceScaleFactor: 1,
  });

  const logoHtml = resolve("../scripts/generate-logo.html");
  console.log("Rendering full logo icon...");
  await page.goto(`file://${logoHtml}`);
  await page.waitForTimeout(600);
  await page.screenshot({ path: "../scripts/master-icon.png", omitBackground: true });

  const fgHtml = resolve("../scripts/generate-foreground.html");
  console.log("Rendering foreground adaptive icon...");
  await page.goto(`file://${fgHtml}`);
  await page.waitForTimeout(600);
  await page.screenshot({ path: "../scripts/master-fg.png", omitBackground: true });

  console.log("Rendered master icons successfully.");
} finally {
  await browser.close();
}
