"""Allow only bounded read-only inspection."""

from inspect_exp_materials import *


def run(a):
    for i in range(3):
        try:
            r = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(ROOT / "scripts/inspect_exp_materials.py"),
                    *sys.argv[1:],
                ],
                capture_output=True,
                timeout=20,
            )
            require(not r.returncode, "inspection failed")
            out = r.stdout[:24000]
            write(a.work / "inspection.txt", out)
            trace(a.work, "tool_runner", sha256=digest(out), retries=i)
            print(out.decode().rstrip())
            return
        except subprocess.TimeoutExpired:
            if i == 2:
                raise


if __name__ == "__main__":
    cli(options(), run)
