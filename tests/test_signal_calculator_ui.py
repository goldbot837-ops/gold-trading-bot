import os, sys, time, subprocess, requests
from playwright.sync_api import sync_playwright

def test_calculator_modal():
    port = 5108
    env = os.environ.copy()
    env['PORT'] = str(port)
    env['SECRET_KEY'] = 'calc-audit-secret-123'
    env['DASHBOARD_PASSWORD'] = 'dreamproject'
    env['DATABASE_URL'] = ''

    server = subprocess.Popen(
        [sys.executable, '-m', 'flask', '--app', 'dashboard.app', 'run', '--port', str(port)],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    base_url = f'http://127.0.0.1:{port}'
    connected = False
    for _ in range(40):
        try:
            r = requests.get(f'{base_url}/login', timeout=1)
            if r.status_code == 200:
                connected = True
                break
        except:
            time.sleep(0.3)

    assert connected, f'Server failed to start on {base_url}'
    print(f'Server ready at {base_url}! Launching Playwright...')
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={'width': 1440, 'height': 1100})
            page = context.new_page()

            # 1. Login
            print('1. Logging in...')
            page.goto(f'{base_url}/login')
            page.wait_for_load_state('load')
            page.fill('input[name="password"]', 'dreamproject')
            page.click('button[type="submit"]')
            page.wait_for_load_state('load')
            page.wait_for_timeout(500)

            # 2. Unlock terminal
            print('2. Unlocking terminal...')
            page.goto(f'{base_url}/')
            page.wait_for_load_state('load')
            page.wait_for_timeout(1000)
            page.evaluate("if(typeof unlock === 'function') unlock(false);")
            page.wait_for_timeout(1000)

            # 3. Switch to G-Brain and render test signal
            print('3. Switching to G-Brain and rendering test signal...')
            page.evaluate("if(typeof sp === 'function') sp('goldbrain');")
            page.wait_for_timeout(500)

            # Inject official test signal into board
            page.evaluate("""
                const testBoard = {
                    signal_num: 162,
                    bias: 'SELL',
                    entry_price: 4387.30,
                    entry_low: 4387.30,
                    entry_high: 4387.30,
                    stop_loss: 4461.14,
                    invalidation: 4460.50,
                    target_1: 4380.20,
                    target_2: 4367.31,
                    target_3: 4357.00,
                    reward_risk: '1:0.1',
                    lots: 1.35,
                    ounces: '135.0',
                    dollar_values: {
                        sl_summary: '-$10,000.00 (-1.0%)',
                        tp1_summary: '+$958.50 (+0.1%)',
                        tp2_summary: '+$2,698.65 (+0.3%)',
                        tp3_summary: '+$4,090.50 (+0.4%)',
                        lots: '1.35',
                        ounces: '135.0'
                    }
                };
                goldBrainRenderBoard(testBoard, testBoard, { signal_num: 162 });
            """)
            page.wait_for_timeout(1000)

            # 4. Check Calculator Button
            calc_btn = page.query_selector('#gb-calc-btn')
            assert calc_btn is not None, 'Calculator button #gb-calc-btn must be present on board'
            print('Calculator button present on Signal Board!')

            # 5. Open Calculator Modal
            print('4. Opening calculator modal...')
            calc_btn.click()
            page.wait_for_timeout(800)

            modal = page.query_selector('#gb-calc-modal')
            assert modal is not None, 'Modal #gb-calc-modal must exist'
            is_hidden = page.evaluate("document.getElementById('gb-calc-modal').classList.contains('hidden')")
            assert not is_hidden, 'Modal must be visible after clicking button'

            # 6. Verify default values
            lot_input = page.query_selector('#gb-calc-lot-input')
            val = lot_input.input_value()
            print(f'Default lot input value: {val}')
            assert float(val) == 1.35, f'Expected default lot 1.35, got {val}'

            sl_payoff = page.query_selector('#gb-calc-row-sl-payoff').inner_text()
            tp1_payoff = page.query_selector('#gb-calc-row-tp1-payoff').inner_text()
            print(f'Default Payoffs: SL: {sl_payoff}, TP1: {tp1_payoff}')
            assert '-' in sl_payoff, 'Stop Loss payoff must be negative'
            assert '+' in tp1_payoff, 'TP1 payoff must be positive'

            # 7. Click preset chip 0.50
            print('5. Testing preset chip 0.50...')
            page.evaluate("calcSetLot(0.50)")
            page.wait_for_timeout(300)
            val_05 = page.query_selector('#gb-calc-lot-input').input_value()
            assert float(val_05) == 0.50, f'Expected 0.50, got {val_05}'
            sl_05 = page.query_selector('#gb-calc-row-sl-payoff').inner_text()
            print(f'Payoff for 0.50 lots: SL: {sl_05}')

            # 8. Use standard calculator keypad: 2 . 5
            print('6. Testing standard keypad: C -> 2 . 5 -> SIMULATE...')
            page.evaluate("calcKey('C')")
            page.evaluate("calcKey('2')")
            page.evaluate("calcKey('.')")
            page.evaluate("calcKey('5')")
            screen_val = page.query_selector('#gb-calc-screen-val').inner_text()
            print(f'Calculator screen readout: {screen_val}')
            assert screen_val == '2.5', f'Expected 2.5 on screen, got {screen_val}'

            page.evaluate("calcApplyResultToLot()")
            page.wait_for_timeout(300)
            val_25 = page.query_selector('#gb-calc-lot-input').input_value()
            assert float(val_25) == 2.50, f'Expected 2.50, got {val_25}'
            sl_25 = page.query_selector('#gb-calc-row-sl-payoff').inner_text()
            print(f'Payoff for 2.50 lots: SL: {sl_25}')

            # 9. Test math operations: 2 * 3 = 6
            print('7. Testing math operation: 2 * 3 = 6...')
            page.evaluate("calcKey('C')")
            page.evaluate("calcKey('2')")
            page.evaluate("calcKey('*')")
            page.evaluate("calcKey('3')")
            page.evaluate("calcKey('=')")
            screen_mult = page.query_selector('#gb-calc-screen-val').inner_text()
            print(f'Multiplication result: {screen_mult}')
            assert float(screen_mult) == 6.0, f'Expected 6 on screen, got {screen_mult}'

            # 10. Reset to official sizing
            print('8. Resetting to official sizing...')
            page.evaluate("calcResetToOfficial()")
            page.wait_for_timeout(300)
            val_reset = page.query_selector('#gb-calc-lot-input').input_value()
            assert float(val_reset) == 1.35, f'Expected reset to 1.35, got {val_reset}'

            # Take screenshot of the open calculator
            screenshot_path = '/Users/shaikmahammadsiddiq/.gemini/antigravity/brain/475298fb-f15b-4dc8-9ce4-c7e0ab3019cd/live_signal_calculator_verified.png'
            page.screenshot(path=screenshot_path, full_page=False)
            print(f'Calculator screenshot saved to: {screenshot_path}')

            # 11. Close modal
            print('9. Closing calculator modal...')
            page.evaluate("closeSignalCalculator()")
            page.wait_for_timeout(300)
            is_hidden_now = page.evaluate("document.getElementById('gb-calc-modal').classList.contains('hidden')")
            assert is_hidden_now, 'Modal must be hidden after calling close'
            print('Modal cleanly closed!')

            print('ALL 11 TEST ASSERTIONS PASSED!')
            browser.close()
    finally:
        server.terminate()

if __name__ == '__main__':
    test_calculator_modal()
