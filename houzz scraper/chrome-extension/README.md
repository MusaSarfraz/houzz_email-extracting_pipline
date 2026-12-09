# Local Page Table Exporter

A clean-room Chrome Manifest V3 extension for selecting repeated records or a
table from the **currently open page** and exporting the selected result as a
CSV file. It does not load remote code, contact a service, or open/click other
pages. The only page inspection starts when the user opens the extension and
selects **Inspect this page**.

This project is not the source code for Instant Data Scraper and does not use
its name, branding, or code. The included fixture is synthetic and intended
only to test generic page structures.

## Load in Chrome

1. Open `chrome://extensions`.
2. Enable **Developer mode**.
3. Select **Load unpacked** and choose this `chrome-extension` directory.
4. Open a page you are authorized to inspect and select the extension icon.
5. Choose **Inspect this page**, review the detected table/list and preview,
   then select **Download CSV**.

Chrome restricts extensions on internal pages such as `chrome://` and the
Chrome Web Store; those pages cannot be inspected.

## Test using the local fixture

From this directory, serve the fixture with Python:

```powershell
python -m http.server 8765 --directory fixtures
```

Open `http://localhost:8765/local-directory.html`, load the unpacked extension,
then inspect the page. Stop the local server with Ctrl+C when finished.

Run the source tests with:

```powershell
npm test
```

No package installation is required.

## Scope and limitations

- Inspection is on-demand and limited to the current tab.
- The extension only reads visible DOM text, table cells, and links. It does
  not call page APIs, fetch URLs, execute site scripts, or scroll/click
  pagination controls.
- Detection is heuristic. A site may render records in a way that is not
  detectable or complete in the current DOM. In particular, virtualized lists
  may expose only the records currently rendered. Always review the preview.
- A bounded scan may omit page elements, candidate groups, or rows; the popup
  reports when the result was bounded.
- CSV cell values that could be interpreted as spreadsheet formulas are
  prefixed with an apostrophe for safer opening in spreadsheet software.
- No site-specific compatibility is claimed for Yellow Pages, Google Maps,
  Houzz, or any other website. Test only pages and data you are authorized to
  process, and follow the site's terms and applicable law.

## Permissions

- `activeTab` grants access to the current page after the user invokes the
  extension.
- `scripting` injects the single on-demand DOM inspection function.
- `downloads` saves the user-selected CSV through Chrome's download manager.

The extension has no host permissions, storage permission, or network client.
