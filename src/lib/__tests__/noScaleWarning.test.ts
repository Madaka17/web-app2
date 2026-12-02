import { describe, it, expect } from "vitest";
import { strings } from "../../i18n.jsx";

// The warning shown on /build-cost when an uploaded plan has no dimensions or scale.
const TEXT = {
  th: "รูปนี้ไม่มีตัวเลขบอกระยะหรือสเกล ขนาดห้องด้านล่างเป็นค่าที่ระบบเดา โปรดแก้เป็นขนาดจริงก่อนดูราคา",
  en: "This image has no dimensions or scale, so the room sizes below are guesses. Correct them to real sizes before reading the cost.",
  zh: "此图没有尺寸标注或比例尺，下方房间尺寸为系统推测，请先改为实际尺寸再查看费用。",
};

describe("no-scale warning text", () => {
  it.each(["th", "en", "zh"] as const)("has the exact %s string", (lang) => {
    expect((strings as Record<string, Record<string, string>>)[lang].bcNoScaleWarn).toBe(TEXT[lang]);
  });
});
