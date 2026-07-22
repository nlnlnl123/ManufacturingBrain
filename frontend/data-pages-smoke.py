from playwright.sync_api import sync_playwright
import sys

PAGES = [
    {
        'path': '/equipment',
        'name': 'equipment',
        'title': '设备状态',
        'checks': ['设备状态'],
    },
    {
        'path': '/workorders',
        'name': 'workorders',
        'title': '工单管理',
        'checks': ['工单管理', '列表', '甘特图'],
    },
    {
        'path': '/knowledge-graph',
        'name': 'knowledge-graph',
        'title': '知识图谱',
        'checks': ['知识图谱'],
    },
    {
        'path': '/trends',
        'name': 'trends',
        'title': '趋势分析',
        'checks': ['趋势分析', '温度+振动', '电流+负载', '全部传感器', '自定义'],
    },
]

def main():
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 900})

        # Collect console errors
        console_errors: list[str] = []
        page.on('console', lambda msg: console_errors.append(msg.text) if msg.type == 'error' else None)

        for item in PAGES:
            page.goto(f'http://localhost:5173{item["path"]}')
            try:
                page.wait_for_load_state('networkidle', timeout=15000)
            except Exception:
                pass  # continue even if backend is unavailable

            page.screenshot(path=f'{item["name"]}-smoke.png', full_page=True)

            for text in item['checks']:
                if page.locator(f'text={text}').count() == 0:
                    errors.append(f'{item["name"]}: missing "{text}"')

            # Page-specific interactions
            if item['name'] == 'trends':
                page.click('button:has-text("自定义")')
                page.wait_for_timeout(300)
                if page.locator('button:has-text("温度")').count() == 0:
                    errors.append('trends: custom mode did not reveal sensor toggles')

                page.goto('http://localhost:5173/trends')
                try:
                    page.wait_for_load_state('networkidle', timeout=15000)
                except Exception:
                    pass
                if page.locator('text=传感器相关性矩阵').is_visible():
                    errors.append('trends: correlation matrix should be hidden by default')
                page.click('text=高级分析')
                page.wait_for_timeout(300)
                if page.locator('text=显示基线').count() == 0:
                    errors.append('trends: baseline toggle not shown after expanding advanced')

        browser.close()

    if errors:
        print('FAIL')
        for e in errors:
            print(' -', e)
        sys.exit(1)

    print('PASS: data pages smoke test succeeded')
    if console_errors:
        print('Console errors captured:')
        for e in console_errors:
            print(' -', e)

if __name__ == '__main__':
    main()
