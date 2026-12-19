#!/usr/bin/env python3
"""GA6 chart watcher: open GA6, find question 2, extract, and publish."""

import base64
import json
import os
import re
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

POLL_SECONDS = int(os.getenv("POLL_SECONDS", "30"))

GA6_URL = os.getenv(
    "GA6_URL",
    "https://exam.sanand.workers.dev/tds-2026-09-ga6",
).strip()

STORAGE_STATE = os.getenv("STORAGE_STATE", "storage_state.json").strip()
STORAGE_STATE_B64 = os.getenv("STORAGE_STATE_B64", "").strip()

ASSIGNMENT_ID_ENV = os.getenv("ASSIGNMENT_ID", "").strip()
DRY_RUN = os.getenv("DRY_RUN", "0") == "1"
HEADLESS = os.getenv("HEADLESS", "1") != "0"

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.getenv("GITHUB_REPO", "").strip()  # user/repo
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main").strip()

DATE_SEARCH_RE = re.compile(r"\b(D\d{2,3})\b", re.I)
NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def log(message):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def ensure_storage_state():
    """Write login cookies from a base64 environment variable if needed."""
    if Path(STORAGE_STATE).exists() or not STORAGE_STATE_B64:
        return

    try:
        data = base64.b64decode(STORAGE_STATE_B64)
        Path(STORAGE_STATE).write_bytes(data)
        log("Created storage_state.json from STORAGE_STATE_B64.")
    except Exception as exc:
        raise RuntimeError(f"Could not decode STORAGE_STATE_B64: {exc}") from exc


# ---------------------------------------------------------------------------
# Browser setup
# ---------------------------------------------------------------------------

def launch_context(playwright):
    browser = playwright.chromium.launch(
        headless=HEADLESS,
        args=["--no-sandbox", "--disable-dev-shm-usage"],
    )

    if Path(STORAGE_STATE).exists():
        context = browser.new_context(storage_state=STORAGE_STATE)
        log("Loaded saved browser session.")
    else:
        context = browser.new_context()
        log("Warning: storage_state.json not found. Login may be required.")

    context.set_default_timeout(30_000)
    return browser, context


# ---------------------------------------------------------------------------
# 1. Open GA6 and find the correct chart link
# ---------------------------------------------------------------------------

def find_target_chart_link(page):
    """Find the Open your chart link belonging to question 2."""
    return page.evaluate(
        r"""
        () => {
          const headingText = "chart without a csv";
          const links = [...document.querySelectorAll("a")].filter(
            link => link.textContent.trim().toLowerCase().includes("open your chart")
          );

          for (const link of links) {
            let element = link;

            for (let depth = 0; depth < 10 && element; depth++) {
              const text = (element.innerText || "").toLowerCase();

              if (text.includes(headingText)) {
                return link.href;
              }

              element = element.parentElement;
            }
          }

          return null;
        }
        """
    )


def wait_for_chart():
    """Poll GA6 until question 2 exposes an Open your chart link."""
    with sync_playwright() as playwright:
        browser, context = launch_context(playwright)
        page = context.new_page()

        try:
            while True:
                try:
                    log("Opening GA6 assignment page.")
                    page.goto(
                        GA6_URL,
                        wait_until="domcontentloaded",
                        timeout=90_000,
                    )

                    try:
                        page.wait_for_load_state("networkidle", timeout=15_000)
                    except Exception:
                        pass

                    page.wait_for_timeout(2_000)
                    body = page.inner_text("body")
                    body_lower = body.lower()

                    if "trouble seeing questions" in body_lower:
                        raise RuntimeError(
                            "GA6 shows the login screen. "
                            "Regenerate storage_state.json."
                        )

                    if "chart without a csv" not in body_lower:
                        log("Question 2 not found. Retrying.")
                        time.sleep(POLL_SECONDS)
                        continue

                    chart_link = find_target_chart_link(page)

                    if chart_link:
                        log("Question 2 chart is open. Following its link.")
                        return chart_link

                    if "no chart currently available" in body_lower:
                        log(
                            "Question 2 chart is closed. "
                            f"Checking again in {POLL_SECONDS} seconds."
                        )
                    else:
                        log(
                            "Question 2 found, but no chart link is visible. "
                            f"Checking again in {POLL_SECONDS} seconds."
                        )

                    time.sleep(POLL_SECONDS)

                except Exception as exc:
                    log(f"Status check failed: {exc}")
                    time.sleep(POLL_SECONDS)

        finally:
            browser.close()


# ---------------------------------------------------------------------------
# 2. Extract chart values
# ---------------------------------------------------------------------------

EXTRACT_JS = r"""
() => {
  const out = {
    datasets: [],
    text: document.body ? document.body.innerText : ""
  };

  function add(labels, values) {
    if (
      Array.isArray(labels) &&
      Array.isArray(values) &&
      labels.length &&
      values.length
    ) {
      out.datasets.push({labels, values});
    }
  }

  // Custom or test data.
  if (window.__CHART_DATA__) {
    const data = window.__CHART_DATA__;

    if (Array.isArray(data)) {
      data.forEach(item => add(item.labels, item.values));
    } else {
      add(
        data.labels || data.categories || data.x,
        data.values || data.data || data.y
      );

      if (Array.isArray(data.datasets)) {
        data.datasets.forEach(dataset => {
          add(
            dataset.labels || data.labels,
            dataset.data || dataset.values
          );
        });
      }
    }
  }

  // Chart.js
  if (window.Chart) {
    const handled = new Set();

    const inspect = chart => {
      if (!chart || handled.has(chart)) return;
      handled.add(chart);

      const labels = (chart.data && chart.data.labels) || [];
      const datasets = (chart.data && chart.data.datasets) || [];

      datasets.forEach(dataset => add(labels, dataset.data || []));
    };

    try {
      if (Chart.instances) {
        Object.values(Chart.instances).forEach(inspect);
      }

      document.querySelectorAll("canvas").forEach(canvas => {
        if (Chart.getChart) {
          inspect(Chart.getChart(canvas));
        }
      });
    } catch (error) {}
  }

  // Highcharts
  if (window.Highcharts && Array.isArray(Highcharts.charts)) {
    Highcharts.charts.filter(Boolean).forEach(chart => {
      const categories =
        (chart.xAxis && chart.xAxis[0] && chart.xAxis[0].categories) || [];

      (chart.series || []).forEach(series => {
        const labels = [];
        const values = [];

        (series.points || []).forEach(point => {
          let label = point.category;

          if (label === undefined) {
            label = point.name;
          }

          if (label === undefined && categories[point.x] !== undefined) {
            label = categories[point.x];
          }

          if (label === undefined) {
            label = point.x;
          }

          labels.push(label);
          values.push(point.y);
        });

        add(labels, values);
      });
    });
  }

  // Plotly
  document.querySelectorAll(".js-plotly-plot").forEach(graph => {
    (graph.data || []).forEach(trace => {
      add(trace.x || [], trace.y || []);
    });
  });

  // ECharts
  if (window.echarts) {
    document.querySelectorAll("div, canvas").forEach(element => {
      try {
        const chart = echarts.getInstanceByDom(element);

        if (!chart) return;

        const option = chart.getOption();
        const xAxis = (option.xAxis && option.xAxis[0]) || {};
        const labels = xAxis.data || [];

        (option.series || []).forEach(series => {
          add(labels, series.data || []);
        });
      } catch (error) {}
    });
  }

  return out;
}
"""


def money(value):
    if isinstance(value, bool) or value is None:
        return None

    if isinstance(value, (int, float)):
        return int(round(value))

    text = str(value).replace("$", "").replace(",", "").strip()
    match = NUMBER_RE.search(text)

    if not match:
        return None

    return int(round(float(match.group(0))))


def date_code(value):
    if not isinstance(value, str):
        return None

    match = DATE_SEARCH_RE.search(value.strip())
    return match.group(1).upper() if match else None


def merge_value(values, code, raw, conflicts):
    number = money(raw)

    if code is None or number is None:
        return

    if code in values and values[code] != number:
        conflicts.add(code)
        return

    values[code] = number


def collect_from_object(obj, values, conflicts):
    if isinstance(obj, dict):
        # Direct mapping: {"D01": 12345}
        for key, raw in obj.items():
            code = date_code(str(key))

            if code:
                merge_value(values, code, raw, conflicts)

        # Row form: {"date": "D01", "revenue": 12345}
        row_code = None

        for raw in obj.values():
            if isinstance(raw, str):
                code = date_code(raw)

                if code:
                    row_code = code
                    break

        if row_code:
            candidates = []

            for key, raw in obj.items():
                number = money(raw)

                if number is None:
                    continue

                key_lower = str(key).lower()
                preferred = any(
                    word in key_lower
                    for word in (
                        "revenue",
                        "sales",
                        "amount",
                        "value",
                        "total",
                        "y",
                    )
                )

                candidates.append((preferred, number))

            if candidates:
                candidates.sort(key=lambda item: item[0], reverse=True)
                merge_value(values, row_code, candidates[0][1], conflicts)

        # Parallel arrays: {"labels": [...], "values": [...]}
        label_keys = ("labels", "categories", "dates", "x")
        value_keys = ("values", "data", "revenue", "sales", "y")

        for label_key in label_keys:
            labels = obj.get(label_key)

            if not isinstance(labels, list):
                continue

            for value_key in value_keys:
                series = obj.get(value_key)

                if isinstance(series, list):
                    for label, raw in zip(labels, series):
                        merge_value(
                            values,
                            date_code(str(label)),
                            raw,
                            conflicts,
                        )

        for raw in obj.values():
            collect_from_object(raw, values, conflicts)

    elif isinstance(obj, list):
        for item in obj:
            collect_from_object(item, values, conflicts)


def extract_assignment(text):
    if ASSIGNMENT_ID_ENV:
        return ASSIGNMENT_ID_ENV

    patterns = [
        r"assignment\s*(?:id)?\s*[:#\-]\s*([A-Za-z0-9][A-Za-z0-9_-]{3,})",
        r"assignment\s+([A-Za-z0-9][A-Za-z0-9_-]{3,})",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.I)

        if match:
            candidate = match.group(1).strip()

            if candidate.lower() not in {
                "id",
                "the",
                "shown",
                "details",
            }:
                return candidate

    return ""


def read_chart(chart_url):
    network_json = []

    with sync_playwright() as playwright:
        browser, context = launch_context(playwright)
        page = context.new_page()

        def remember_json(response):
            try:
                content_type = response.headers.get("content-type", "").lower()

                if (
                    "json" not in content_type
                    and not response.url.endswith(".json")
                ):
                    return

                body = response.text()

                if "D0" in body or "revenue" in body.lower():
                    network_json.append(body[:2_000_000])

            except Exception:
                pass

        page.on("response", remember_json)

        try:
            log("Loading chart page.")
            page.goto(
                chart_url,
                wait_until="domcontentloaded",
                timeout=90_000,
            )

            try:
                page.wait_for_load_state("networkidle", timeout=15_000)
            except Exception:
                pass

            page.wait_for_timeout(8_000)

            extracted = page.evaluate(EXTRACT_JS)
            page_title = page.title()
            page_text = extracted.get("text", "")

        finally:
            browser.close()

    values = {}
    conflicts = set()

    for dataset in extracted.get("datasets", []):
        labels = dataset.get("labels", [])
        series = dataset.get("values", [])

        for label, raw in zip(labels, series):
            code = date_code(str(label))

            if code:
                merge_value(values, code, raw, conflicts)

    for body in network_json:
        try:
            collect_from_object(json.loads(body), values, conflicts)
        except Exception:
            continue

    if conflicts:
        log(f"Warning: conflicting values seen for: {sorted(conflicts)}")

    assignment = extract_assignment(page_text + "\n" + page_title)

    debug_text = (
        f"TITLE: {page_title}\n\n"
        f"PAGE TEXT:\n{page_text}\n\n"
        "EXTRACTED DATASETS:\n"
        f"{json.dumps(extracted.get('datasets', []), indent=2)}"
    )
    Path("debug_page.txt").write_text(debug_text, encoding="utf-8")

    if not assignment:
        raise RuntimeError(
            "Could not find the assignment ID. "
            "Set the ASSIGNMENT_ID environment variable."
        )

    if not values:
        raise RuntimeError(
            "No date-code values found. Check debug_page.txt "
            "and adjust the extractor."
        )

    ordered = {key: values[key] for key in sorted(values)}

    log(f"Extracted {len(ordered)} date codes for assignment {assignment}.")
    return {"assignment": assignment, "values": ordered}


# ---------------------------------------------------------------------------
# 3. Publish to GitHub as one commit
# ---------------------------------------------------------------------------

README_TEXT = """# GA6 Night Chart

This repository contains revenue values extracted from the interactive
TDS GA6 "The chart without a CSV" chart.

- `report.json` contains the assignment ID and every date-code value.
- `extract.txt` contains the extraction script and reproduction instructions.
"""


def github_request(method, url, **kwargs):
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    response = requests.request(
        method,
        url,
        headers=headers,
        timeout=60,
        **kwargs,
    )
    response.raise_for_status()
    return response.json()


def publish_to_github(report):
    if not GITHUB_TOKEN or not GITHUB_REPO:
        raise RuntimeError(
            "Set GITHUB_TOKEN and GITHUB_REPO before publishing."
        )

    api = f"https://api.github.com/repos/{GITHUB_REPO}"

    ref = github_request(
        "GET",
        f"{api}/git/ref/heads/{GITHUB_BRANCH}",
    )
    head_sha = ref["object"]["sha"]

    head_commit = github_request(
        "GET",
        f"{api}/git/commits/{head_sha}",
    )
    base_tree = head_commit["tree"]["sha"]

    monitor_source = Path(__file__).read_text(encoding="utf-8")

    extract_text = (
        "GA6 chart extraction instructions\n"
        "=================================\n\n"
        "The monitor opens the GA6 assignment page, locates question 2, "
        "and checks for an Open your chart link every 30 seconds.\n\n"
        "When the chart opens, Chromium reads chart-library data or JSON "
        "responses, validates all D## date codes, and publishes report.json.\n\n"
        "Run with: python monitor.py\n\n"
        "Required environment variables: GA6_URL, STORAGE_STATE or "
        "STORAGE_STATE_B64, GITHUB_TOKEN, GITHUB_REPO, GITHUB_BRANCH.\n\n"
        "Complete source used for extraction:\n\n"
        f"{monitor_source}\n"
    )

    files = {
        "report.json": json.dumps(report, indent=2) + "\n",
        "README.md": README_TEXT,
        "extract.txt": extract_text,
    }

    tree_entries = []

    for path, content in files.items():
        blob = github_request(
            "POST",
            f"{api}/git/blobs",
            json={"content": content, "encoding": "utf-8"},
        )

        tree_entries.append(
            {
                "path": path,
                "mode": "100644",
                "type": "blob",
                "sha": blob["sha"],
            }
        )

    new_tree = github_request(
        "POST",
        f"{api}/git/trees",
        json={
            "base_tree": base_tree,
            "tree": tree_entries,
        },
    )

    new_commit = github_request(
        "POST",
        f"{api}/git/commits",
        json={
            "message": "Add GA6 chart report",
            "tree": new_tree["sha"],
            "parents": [head_sha],
        },
    )

    github_request(
        "PATCH",
        f"{api}/git/refs/heads/{GITHUB_BRANCH}",
        json={"sha": new_commit["sha"]},
    )

    permalink = (
        f"https://github.com/{GITHUB_REPO}/blob/"
        f"{new_commit['sha']}/report.json"
    )

    log(f"Published report: {permalink}")
    return permalink


# ---------------------------------------------------------------------------
# 4. Main loop
# ---------------------------------------------------------------------------

def main():
    ensure_storage_state()

    while True:
        try:
            chart_url = wait_for_chart()
            report = read_chart(chart_url)

            Path("report.json").write_text(
                json.dumps(report, indent=2) + "\n",
                encoding="utf-8",
            )

            log("Wrote report.json:")
            print(json.dumps(report, indent=2), flush=True)

            if DRY_RUN:
                log("DRY_RUN enabled. Skipping GitHub publish.")
                return

            permalink = publish_to_github(report)

            log("Submit this commit permalink:")
            print(permalink, flush=True)
            return

        except Exception as exc:
            log(f"Attempt failed: {exc}")
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
