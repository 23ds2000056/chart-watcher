from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    context = browser.new_context()
    page = context.new_page()

    page.goto(
        "https://exam.sanand.workers.dev/tds-2026-09-ga6",
        wait_until="domcontentloaded",
        timeout=90_000,
    )

    print("\nA browser window has opened.")
    print("Log in fully and confirm that the GA6 page is visible.")
    print("Then return to this terminal and press Enter.\n")

    input("Press Enter after GA6 is fully loaded... ")

    context.storage_state(path="storage_state.json")
    browser.close()

print("Created storage_state.json")
