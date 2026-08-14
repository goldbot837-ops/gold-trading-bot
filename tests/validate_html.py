import sys
from html.parser import HTMLParser

class HTMLValidator(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.errors = []

    def handle_starttag(self, tag, attrs):
        # We only track structural container tags that should be closed
        if tag in ("div", "span", "section", "p", "a", "button", "table", "thead", "tbody", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.tags.append((tag, self.getpos()))

    def handle_endtag(self, tag):
        if tag in ("div", "span", "section", "p", "a", "button", "table", "thead", "tbody", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6"):
            if not self.tags:
                self.errors.append(f"Unexpected closing tag </{tag}> at line {self.getpos()[0]}, col {self.getpos()[1]}")
                return
            expected, pos = self.tags.pop()
            if expected != tag:
                self.errors.append(f"Mismatched tag: expected </{expected}> (opened at line {pos[0]}, col {pos[1]}), but got </{tag}> at line {self.getpos()[0]}, col {self.getpos()[1]}")

def validate_file(filepath):
    with open(filepath, "r", encoding="utf-8") as f:
        html_content = f.read()

    parser = HTMLValidator()
    parser.feed(html_content)
    
    if parser.errors:
        print(f"HTML Validation Errors found in {filepath}:")
        for err in parser.errors[:20]:
            print(f" - {err}")
        return False
    else:
        print(f"HTML structure in {filepath} is valid!")
        return True

if __name__ == "__main__":
    import os
    target = "/Users/shaikmahammadsiddiq/trading-bot/dashboard/templates/index.html"
    success = validate_file(target)
    sys.exit(0 if success else 1)
