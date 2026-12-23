# UNGHOST: proposals that close (no AI inside)


1. Run locally: `pip install -r requirements.txt && BASE_URL=http://localhost:8000 uvicorn app:app --port 8000`


2. Deploy: push this folder to GitHub, create a Render "Web Service" (Docker), add a 1 GB disk at /data, set BASE_URL to your https URL.


3. Connect Claude: open your site, click "Create my free account", copy the connector link on the dashboard,
Claude > Settings > Connectors > Add custom connector > paste.


4. Contains no AI keys: `grep -ri "openai\|anthropic\|api_key" app.py` returns nothing.
