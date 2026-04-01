import urllib.request
import re
import base64

url = "https://early.surge.xyz/discovery/skadooch"
req = urllib.request.Request(url)

# Add basic auth
base64string = base64.b64encode(b'admin:JBRv2xWG7AzwVrLz88').decode('utf-8')
req.add_header("Authorization", "Basic %s" % base64string)

try:
    response = urllib.request.urlopen(req)
    html = response.read().decode('utf-8')
    
    # Look for 0x addresses
    addresses = set(re.findall(r'0x[a-fA-F0-9]{40}', html))
    print(f"Found {len(addresses)} unique 0x addresses.")
    for addr in addresses:
        print(addr)
        
    print("---------------------------------")
    # Also grab Next.js page props JSON inside HTML to see if capital is mentioned
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.+?)</script>', html)
    if match:
        data = match.group(1)
        if "capital" in data.lower() or "hackathon" in data.lower() or "vault" in data.lower():
            print("Found mentions of capital/hackathon/vault in data payload.")
            # Let's save a snippet around the hit
            idx = data.lower().find("vault")
            if idx > 0:
                print(data[max(0, idx-100):min(len(data), idx+100)])
except Exception as e:
    print("Error:", e)
