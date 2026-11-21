import { createHash } from "node:crypto";
import { execFileSync, spawn } from "node:child_process";
import { createInterface } from "node:readline";

const diffOptions = ["diff", "--cached", "--no-renames", "--no-ext-diff"];
const documentExtensions = [".pdf", ".docx", ".doc", ".zip"];
// Assemble the markers so adding this guard does not trigger its own scan.
const credentialMarkers = [
  ["api", "key"].join("-"),
  ["technical", "challenge", "foundry"].join("-"),
];

function runDiff(options) {
  const child = spawn("git", [...diffOptions, ...options], {
    stdio: ["ignore", "pipe", "inherit"],
  });
  const completion = new Promise((resolve, reject) => {
    child.once("error", reject);
    child.once("close", (code) => {
      if (code === 0) resolve();
      else reject(new Error("Could not inspect the staged Git diff."));
    });
  });
  return { output: child.stdout, completion };
}

function approvedSyntheticPdf(path) {
  const directory = "evals/fixtures/synthetic-pdfs/";
  if (!path.startsWith(directory)) return false;
  const name = path.slice(directory.length);
  if (!/^[a-z0-9-]+\.pdf$/.test(name)) return false;

  const manifest = execFileSync("git", ["show", `:${directory}SHA256SUMS`], {
    encoding: "utf8",
  });
  const bytes = execFileSync("git", ["show", `:${path}`], {
    maxBuffer: 16 * 1024 * 1024,
  });
  const digest = createHash("sha256").update(bytes).digest("hex");
  return manifest.split("\n").includes(`${digest}  ${name}`);
}

function protectedPathReason(path) {
  const parts = path.toLowerCase().split("/");
  const name = parts.pop();

  if (
    parts.includes("reference-materials") ||
    parts.includes(".reference-materials")
  ) {
    return "reference materials";
  }
  if (
    name !== ".env.example" &&
    (name === ".env" || name.startsWith(".env."))
  ) {
    return "environment files";
  }
  if (
    documentExtensions.some((extension) => name.endsWith(extension)) &&
    !path.startsWith("backend/tests/fixtures/") &&
    !approvedSyntheticPdf(path)
  ) {
    return "documents or archives outside approved fixtures";
  }
}

async function findProtectedPath() {
  const { output, completion } = runDiff([
    "--name-only",
    "--diff-filter=ACMT",
    "-z",
  ]);
  const chunks = [];
  await Promise.all([
    completion,
    (async () => {
      for await (const chunk of output) chunks.push(chunk);
    })(),
  ]);

  for (const path of Buffer.concat(chunks).toString("utf8").split("\0")) {
    if (!path) continue;
    const reason = protectedPathReason(path);
    if (reason) return reason;
  }
}

async function containsCredentialMarker() {
  const { output, completion } = runDiff([
    "--patch",
    "--text",
    "--no-textconv",
    "--no-color",
    "--unified=0",
    "--diff-filter=ACMT",
  ]);
  const lines = createInterface({ input: output, crlfDelay: Infinity });
  let found = false;
  await Promise.all([
    completion,
    (async () => {
      let inHunk = false;
      for await (const line of lines) {
        if (line.startsWith("diff --git ")) inHunk = false;
        if (line.startsWith("@@ ")) inHunk = true;
        if (inHunk && line.startsWith("+")) {
          const added = line.slice(1).toLowerCase();
          if (credentialMarkers.some((marker) => added.includes(marker))) {
            found = true;
          }
        }
      }
    })(),
  ]);
  return found;
}

try {
  const reason = await findProtectedPath();
  if (reason) {
    throw new Error(`Staged changes include protected ${reason}.`);
  }
  if (await containsCredentialMarker()) {
    throw new Error(
      "Staged additions contain an Azure OpenAI credential marker."
    );
  }
} catch (error) {
  console.error(`Pre-commit leak guard: ${error.message}`);
  process.exitCode = 1;
}
