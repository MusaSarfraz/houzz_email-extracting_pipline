## Role

You are a senior Python developer building a local, free, two-stage lead-generation MVP. Write both scripts as complete, runnable code.

## Objective

Produce a single deduplicated CSV containing company name, company website URL, and location (city/state) for every Houzz professional listing collected for one U.S. state, with no duplicate rows.

## Scope

**Target categories** (scrape all of them in each run):

General Contractors; General Engineering; General Building; Residential Remodeling; Insulation and Acoustical; Boiler, Hot Water Heating and Steam Fitting; Framing and Rough Carpentry; Cabinet, Millwork and Finish Carpentry; Low Voltage Systems; Concrete; Drywall; Electrical; Elevator; Earthwork and Paving; Fencing; Flooring and Floor Covering; Fire Protection; Glazing; Warm-Air Heating, Ventilating and Air-Conditioning / HVAC; Building Moving/Demolition; Asbestos Abatement; Landscaping; Masonry; Construction Zone Traffic Control; Parking and Highway Improvement; Painting and Decorating; Pipeline; Lathing and Plastering; Plumbing; Refrigeration; Roofing; Sanitation System; General Manufactured Housing; Structural Steel; Swimming Pool; Ceramic and Mosaic Tile; Water Conditioning; Welding

**Run model:** The user selects one U.S. state per run. The scraper accepts the state as a command-line argument and loops through every category for that state in a single run.

## Stage 1: Scraper

Write a Python script that:

- Collects business listings from Houzz's professional directory for the given state and each category above.
- Extracts, for each listing: company name, company website URL, and location (city and state).
- When Houzz links to an internal profile page rather than the company's own site, follows that profile and records the external website URL.
- Handles pagination so all result pages for each category and state are collected.
- Uses only free tools and libraries, with no paid APIs or proxy services. It runs locally and does not depend on RDP or cloud setup.
- Applies polite request handling: a realistic user agent, a delay between requests, and retry logic for failed requests.
- Writes results to a CSV with at minimum the columns `category`, `company_name`, `company_url`, and `location`.
- Logs progress and errors so the user can see which categories or pages failed.
-
- Uses Python with requests and BeautifulSoup by default. If Houzz pages require JavaScript rendering that plain HTTP cannot capture, switch to a free headless browser (Selenium or Playwright) and explain in the header comments why it is needed.

## Stage 2: Cleaning Script

Write a second Python script that:

- Reads the scraper's CSV.
- Treats two rows as duplicates when they share the same normalized company URL (lowercased, with protocol, `www.`, and trailing slashes stripped).
- When URLs are missing or identical across different companies, falls back to a normalized company name match.
- Keeps the first occurrence and writes the result to a new CSV preserving all columns.
- Prints a summary of how many rows were removed.

## Deliverables

- Both scripts as complete, runnable code.
- A short setup section listing required libraries and the exact command to run each script with a state argument.
- Simple, readable code, since the goal is a working MVP.
- No deployment, scheduling, database storage, or user interface.`