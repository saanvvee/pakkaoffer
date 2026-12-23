# PakkaOffer

Students get the same fake job, internship and hackathon messages, but each one checks alone.
PakkaOffer joins their reports together. Claude reads the message, the app remembers and matches it.

**There is no AI inside this app** and it needs no AI keys. The student's own Claude does the reading and writing.

1. A student shares a message with Claude.
2. Claude pulls out the phone, email, UPI ID and links, and calls the app over MCP.
3. The app matches them with earlier reports, or opens a draft case.
4. A placement officer edits and publishes the alert. Nothing is public before that.
5. Anyone can search a sender or share the alert, with no login.

## Files
- `app.py`: web pages and officer login
- `mcp_server.py`: the three actions Claude can use (`check_sender`, `report_message`, `list_alerts`)
- `db.py`: saving, cleaning and matching sender details

## Run it on your laptop
    pip install -r requirements.txt
    python app.py

Open http://localhost:5000. Demo officer login: `officer` / `pakka-demo`. The MCP address is `/mcp`.

## Known limits
Reports are not proof and colleges are self-declared. There is one shared officer login. The starting cases are made-up sample data.
