#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const esbuildBin = resolve(__dirname, "../ui/node_modules/.bin/esbuild");
const entryFile = resolve(__dirname, "src/content_entry.mjs");
const outFile = resolve(__dirname, "src/content.js");

execFileSync(
  esbuildBin,
  [
    entryFile,
    "--bundle",
    "--format=iife",
    "--target=chrome114",
    "--charset=utf8",
    `--outfile=${outFile}`,
  ],
  { stdio: "inherit" }
);
console.log(`Bundled ${outFile}`);
