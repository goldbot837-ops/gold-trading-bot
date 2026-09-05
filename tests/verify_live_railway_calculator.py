import time
from playwright.sync_api import sync_playwright

def verify_live_calculator_on_railway():
    url = "https://web-production-8e2e7.up.railway.app"
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 1100})
        page = context.new_page()

        print("1. Logging into live Railway app...")
        page.goto(f"{url}/login")
        page.wait_for_load_state("load")
        page.fill('input[name="password"]', "dreamproject")
        page.click('button[type="submit"]')
        page.wait_for_load_state("load")
        page.wait_for_timeout(1000)

        print("2. Opening dashboard & unlocking...")
        page.goto(f"{url}/")
        page.wait_for_load_state("load")
        page.wait_for_timeout(2000)
        page.evaluate("if(typeof unlock === 'function') unlock(false);")
        page.wait_for_timeout(1500)

        print("3. Switching to G-Brain and restoring Signal #162...")
        page.evaluate("if(typeof sp === 'function') sp('goldbrain');")
        page.wait_for_timeout(1500)
        page.evaluate("if(typeof goldBrainReturnSignal === 'function') goldBrainReturnSignal(162);")
        page.wait_for_timeout(3000)

        # Verify Calculator Button
        calc_btn = page.query_selector("#gb-calc-btn")
        assert calc_btn is not None, "Calculator button #gb-calc-btn must be present on Signal Board"
        print("Calculator button verified on live Signal Board!")

        # Open Calculator Modal
        print("4. Opening Scenario Calculator Modal...")
        calc_btn.click()
        page.wait_for_timeout(1500)

        modal = page.query_selector("#gb-calc-modal")
        assert modal is not None, "Calculator modal must exist"
        is_hidden = page.evaluate("document.getElementById('gb-calc-modal').classList.contains('hidden')")
        assert not is_hidden, "Calculator modal must be visible"

        # Check default values
        lot_val = page.query_selector("#gb-calc-lot-input").input_value()
        sl_payoff = page.query_selector("#gb-calc-row-sl-payoff").inner_text()
        tp1_payoff = page.query_selector("#gb-calc-row-tp1-payoff").inner_text()
        tp2_payoff = page.query_selector("#gb-calc-row-tp2-payoff").inner_text()
        tp3_payoff = page.query_selector("#gb-calc-row-tp3-payoff").inner_text()

        print(f"Live Default Lot: {lot_val}")
        print(f"Live SL Payoff: {sl_payoff}")
        print(f"Live TP1 Payoff: {tp1_payoff}")
        print(f"Live TP2 Payoff: {tp2_payoff}")
        print(f"Live TP3 Payoff: {tp3_payoff}")

        # Test preset chip 2.00
        print("5. Clicking 2.00 Lots preset chip...")
        page.evaluate("calcSetLot(2.00);")
        page.wait_for_timeout(1000)
        lot_val_2 = page.query_selector("#gb-calc-lot-input").input_value()
        sl_payoff_2 = page.query_selector("#gb-calc-row-sl-payoff").inner_text()
        print(f"Updated Lot: {lot_val_2}")
        print(f"Updated SL Payoff for 2.00 lots: {sl_payoff_2}")

        screenshot_path = "/Users/shaikmahammadsiddiq/.gemini/antigravity/brain/475298fb-f15b-4dc8-9ce4-c7e0ab3019cd/live_railway_calculator_production_verified.png"
        page.screenshot(path=screenshot_path, full_page=False)
        print(f"Live production screenshot saved to: {screenshot_path}")

        browser.close()

if __name__ == "__main__":
    verify_live_calculator_on_railway()
