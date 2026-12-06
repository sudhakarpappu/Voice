This is a [Next.js](https://nextjs.org) project bootstrapped with [`create-next-app`](https://nextjs.org/docs/app/api-reference/cli/create-next-app).

## Getting Started

First, run the development server:

```bash
npm run dev
# or
yarn dev
# or
pnpm dev
# or
bun dev
```

Open [http://localhost:3000](http://localhost:3000) with your browser to see the result.

You can start editing the page by modifying `app/page.tsx`. The page auto-updates as you edit the file.

This project uses [`next/font`](https://nextjs.org/docs/app/building-your-application/optimizing/fonts) to automatically optimize and load [Geist](https://vercel.com/font), a new font family for Vercel.

## Deploying / Required Environment Variables

This is a separate Vercel deployment from the Python backend. The following environment variables must be set for both local development and production/preview deployments:

- **`DATABASE_URL`** — Neon Postgres connection string shared with the Python backend. This app queries call logs from the same database.
- **`INTERNAL_PASSWORD`** — Shared password protecting the `/internal/*` routes (see `middleware.ts` and `app/api/internal-login/route.ts`).

**For local development:** Create a `web/.env.local` file (gitignored) and set both variables there.

**For Vercel:** Set both variables in the Vercel project dashboard under Settings > Environment Variables, or use `vercel env add` from the CLI. They should be added to all three environments (Production, Preview, Development).

## Learn More

To learn more about Next.js, take a look at the following resources:

- [Next.js Documentation](https://nextjs.org/docs) - learn about Next.js features and API.
- [Learn Next.js](https://nextjs.org/learn) - an interactive Next.js tutorial.

You can check out [the Next.js GitHub repository](https://github.com/vercel/next.js) - your feedback and contributions are welcome!

## Deploy on Vercel

The easiest way to deploy your Next.js app is to use the [Vercel Platform](https://vercel.com/new?utm_medium=default-template&filter=next.js&utm_source=create-next-app&utm_campaign=create-next-app-readme) from the creators of Next.js.

Check out our [Next.js deployment documentation](https://nextjs.org/docs/app/building-your-application/deploying) for more details.

## Funder impact portal

The impact overview and check-in drill-down run when `DATABASE_URL` points to
`vismaye_live_test`, including on the dedicated funder deployment. The overview
defaults to fictional demo data. **Real calls only** shows recorded calls in the
test database. The staff call log and review queue use their existing internal login.

From `web/`, initialize the test-only reporting table and seed the demo:

```sh
node --env-file=/path/to/test-db.env scripts/seed-impact-demo.mjs
```

The file supplies `TEST_DATABASE_URL`. The script checks the database name on
both the client and server, and rerunning it updates only the reserved
`impact-demo-` call records. Set `DATABASE_URL` and `INTERNAL_PASSWORD` on the
dedicated funder project. For the existing web project, use per-deployment
overrides on test previews.

### Reporting definitions

- Call counts include completed calls and finished calls with a saved report.
- Facilitator reach counts distinct recorded caller identities. The demo uses
  fictional facilitator names. Records without an identity contribute to other
  metrics but not facilitator reach.
- Children reached sums the reported group size across check-ins. Repeat
  attendance can appear in that total. Teaching hours use the saved value or
  derive it from sessions and minutes per class when both are available.
- Week boundaries follow India time. Each check-in contributes to at most one
  broad topic category. Centre and support figures require a recorded value.
- Recorded test calls use the saved extraction narrative, a facilitator
  quote and name-cleaned conversation turns. Prepared excerpts in
  `impact_call_reports` take precedence. Staff can hide a call’s story,
  quote and transcript from its detail page under `/internal/review`.
- A saved support issue contributes to the dashboard count. Private staff
  notes and review flags stay in staff review. Follow-ups count only when
  explicitly recorded. The funder view shows at most the final four digits
  of the caller number and removes known names and contact information from
  the displayed text.
- Hours are added at their stored precision and displayed as whole numbers.
  A call without a reported duration says “Not asked in this call.”

### Brand assets

The wordmark is the public [ViKa logo](https://www.vismayakalike.org/logo_with_text.png).
The hero photograph of a learning-centre drawing comes from the **Photos from
our learning centres** gallery on the [Vismaya Kalike homepage](https://www.vismayakalike.org/en)
(original image filename `IMG-20260201-WA0039.jpg`).
