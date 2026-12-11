# Paste this into a Python shell in your project root, or save as list_endpoints.py and run it
import re
with open('app/modules/engineering/api.py', 'r', encoding='utf-8') as f:
    content = f.read()

# Find every @api_bp.route decorator and the function def that follows it
pattern = r'@api_bp\.route\(([^)]+)\)(?:\s*\n\s*@[^\n]+)*\s*\ndef\s+(\w+)'
matches = re.findall(pattern, content)
for route, func in matches:
    print(f'{func:40s} {route}')