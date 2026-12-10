# Food Bridge

"Don't waste food when someone is waiting for a meal."

Donors list surplus food. People in need and animal feeders view and request it.
Built with Streamlit, Python and MySQL.

## Run on Windows (VS Code)

1. Install Python 3.13 and MySQL Community Server.
2. Run `setup.sql` once in MySQL Workbench.
3. In the project folder:

```
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m streamlit run app.py
```

Click **Load demo data** in the sidebar. Demo password: `demo123`.

## Run on Google Colab

Upload `FoodBridge_App.ipynb`, then run Step 1 and Step 2.
