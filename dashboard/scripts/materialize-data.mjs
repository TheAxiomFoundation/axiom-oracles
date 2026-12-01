import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scripts = dirname(fileURLToPath(import.meta.url));
const repositoryRoot = resolve(scripts, "../..");
const helper = join(repositoryRoot, "scripts", "oracle_data.py");
const projectPython = join(repositoryRoot, ".venv", "bin", "python");
const python = existsSync(projectPython) ? projectPython : "python3";
const materialize =
  process.env.AXIOM_ORACLES_DATA_SOURCE !== "checkout" &&
  existsSync(helper) &&
  existsSync(join(repositoryRoot, ".git"));
const args = materialize
  ? [helper, "materialize"]
  : [
      join(scripts, "record_level.py"),
      join(scripts, "../public/data"),
      "--affected-map",
      join(repositoryRoot, "comparisons/affected_map.json"),
    ];

try {
  execFileSync(python, args, { cwd: repositoryRoot, stdio: "inherit" });
} catch (error) {
  if (!Number.isInteger(error.status)) {
    console.error(`Unable to check oracle data before serving it: ${error.message}`);
  }
  process.exit(Number.isInteger(error.status) ? error.status : 1);
}
