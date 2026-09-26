import puppeteer from "puppeteer";
import fs from "fs";
import path from "path";

interface WikimediaImageInfo {
  url?: string;
}

interface WikimediaPage {
  imageinfo?: WikimediaImageInfo[];
}

interface WikimediaSearchResponse {
  query?: {
    pages?: Record<string, WikimediaPage>;
  };
}

async function scrapeAndDownloadImage(topic: string): Promise<void> {
  const browser = await puppeteer.launch({ headless: true });
  const page = await browser.newPage();

  try {
    const searchUrl = new URL("https://commons.wikimedia.org/w/api.php");
    searchUrl.search = new URLSearchParams({
      action: "query",
      generator: "search",
      gsrsearch: topic,
      gsrnamespace: "6",
      gsrlimit: "1",
      prop: "imageinfo",
      iiprop: "url",
      format: "json",
      origin: "*",
    }).toString();

    await page.goto(searchUrl.toString(), { waitUntil: "domcontentloaded" });
    const responseText = await page.$eval("body", (body) => body.textContent ?? "");
    const searchResponse = JSON.parse(responseText) as WikimediaSearchResponse;
    const firstResult = Object.values(searchResponse.query?.pages ?? {})[0];
    const imageUrl = firstResult?.imageinfo?.[0]?.url;
    if (!imageUrl) throw new Error("The image did not contain a source URL");
    console.log(`Found image URL: ${imageUrl}`);

    const response = await fetch(imageUrl);
    if (!response.ok) throw new Error(`Failed to fetch image: ${response.statusText}`);

    const arrayBuffer = await response.arrayBuffer();
    const buffer = Buffer.from(arrayBuffer);

    const safeTopic = topic
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_|_$/g, "");
    const filename = `${safeTopic || "image"}_${Date.now()}.jpg`;
    fs.writeFileSync(path.join(process.cwd() + "/images", filename), buffer);

    console.log(`Successfully saved image as: ${filename}`);
  } catch (error: unknown) {
    const message = error instanceof Error ? error.message : String(error);
    console.error("Error during scraping:", message);
  } finally {
    await browser.close();
  }
}

const topic = process.argv.slice(2).join(" ").trim() || "cyberpunk city";
scrapeAndDownloadImage(topic).catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  console.error("Scraper failed:", message);
  process.exitCode = 1;
});
