import assert from "node:assert/strict";
import test from "node:test";
import { impactContent, teachingHours } from "./impact-content.ts";
import { formatImpactNumber } from "./impact-metrics.ts";

const saved = {
  note: [
    "Call summary: Demo Person ran an activity with [child].",
    "Urgent: Private support note.",
    "Quotes: Everyone tried it. | A second quote.",
    "Review: Staff-only reason.",
  ].join("\n"),
  highlight: "An older highlight.",
  story: null,
  quote: null,
  issue: null,
  followUp: null,
  transcript: null,
  conversation: [{ question: "What changed?", answer: "Demo Person taught the class. Contact +00 00000 00000." }],
  facilitatorNames: ["Demo Person"],
  hidden: false,
};

test("uses the saved extraction and redacts identifiers from the cleaned turns", () => {
  const result = impactContent(saved);
  assert.equal(result.story, "[facilitator] ran an activity with [child].");
  assert.equal(result.quote, "Everyone tried it.");
  assert.equal(result.transcript[0].answer, "[facilitator] taught the class. Contact [phone number].");
  assert.ok(!JSON.stringify(result).includes("Private support note."));
  assert.ok(!JSON.stringify(result).includes("Staff-only reason."));
  assert.ok(result.issue);
  assert.equal(result.followUp, null);
});

test("hides narrative, quote and turns while keeping the support counts usable", () => {
  const result = impactContent({ ...saved, issue: "Private detail", followUp: "Resolved", hidden: true });
  assert.deepEqual(result, {
    story: null,
    quote: null,
    transcript: null,
    issue: "A support issue was raised during this check-in.",
    followUp: "A follow-up was recorded.",
  });
});

test("keeps unchecked turns out and prefers prepared funder excerpts", () => {
  const result = impactContent({ ...saved, note: "Review: extraction failed" });
  assert.equal(result.transcript, null);
  const prepared = impactContent({
    ...saved,
    story: "Prepared story.",
    quote: "Prepared quote.",
    transcript: [{ question: "Prepared question?", answer: "Prepared answer." }],
  });
  assert.equal(prepared.story, "Prepared story.");
  assert.equal(prepared.quote, "Prepared quote.");
  assert.equal(prepared.transcript[0].answer, "Prepared answer.");
});

test("computes teaching duration from reported time and rounds only for display", () => {
  assert.equal(teachingHours(2.25, 4, 60), 2.25);
  assert.equal(teachingHours(null, 3, 45), 2.25);
  assert.equal(teachingHours(null, 3, null), null);
  assert.equal(teachingHours(0, 3, 45), 0);
  assert.equal(formatImpactNumber(307.3), "307");
});
