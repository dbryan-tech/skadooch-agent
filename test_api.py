import sys
sys.path.insert(0, 'src')
from skadooch.service import create_app
from fastapi.testclient import TestClient
import traceback

try:
    app = create_app()
    client = TestClient(app)
    response = client.get("/status")
    print("STATUS CODE:", response.status_code)
    print("RESPONSE:", response.text)
except Exception as e:
    traceback.print_exc()
