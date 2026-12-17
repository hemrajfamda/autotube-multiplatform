/**
 * AutoTube MultiPlatform Automation — Google Apps Script Dashboard & Manual Trigger
 *
 * PURPOSE:
 * - Builds a live Dashboard sheet summarizing queue counts, pending videos, and recent history.
 * - Allows manually triggering the GitHub Actions workflow via GitHub REST API.
 * - Does NOT download, process, or upload binary video files.
 *
 * SETUP:
 * 1. Open your Google Sheet -> Extensions -> Apps Script.
 * 2. Paste this file and save.
 * 3. Go to Project Settings -> Script Properties and add:
 *      GITHUB_TOKEN         = <GitHub Fine-Grained PAT with Actions: Read and Write>
 *      GITHUB_OWNER         = <Your GitHub username>
 *      GITHUB_REPO          = <Your new AutoTube-MultiPlatform repo name>
 *      GITHUB_WORKFLOW_FILE = upload.yml
 *      GITHUB_REF           = main
 * 4. Reload your Google Sheet to use the "AutoTube Menu".
 */

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu("AutoTube Control")
    .addItem("Refresh Dashboard Summary", "refreshAutoTubeDashboard")
    .addItem("Trigger GitHub Actions Upload Now", "triggerGitHubWorkflow")
    .addToUi();
}

function refreshAutoTubeDashboard() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var queueSheet = ss.getSheetByName("queue");
  if (!queueSheet) {
    SpreadsheetApp.getUi().alert("Worksheet 'queue' not found.");
    return;
  }

  var data = queueSheet.getDataRange().getValues();
  if (data.length < 2) {
    SpreadsheetApp.getUi().alert("Queue sheet has no jobs yet.");
    return;
  }

  var headers = data[0];
  var col = {};
  for (var i = 0; i < headers.length; i++) {
    col[headers[i]] = i;
  }

  var counts = {
    total: 0,
    SUCCESS: 0,
    PARTIAL_SUCCESS: 0,
    PENDING: 0,
    PROCESSING: 0,
    FAILED: 0,
    CANCELLED: 0
  };

  var pendingRows = [];
  var recentHistory = [];

  for (var r = 1; r < data.length; r++) {
    var row = data[r];
    var status = String(row[col["status"]] || "").toUpperCase();
    if (!row[col["job_id"]]) continue;

    if (counts.hasOwnProperty(status)) {
      counts[status]++;
    }
    if (status !== "CANCELLED") {
      counts.total++;
    }

    if (status === "PENDING") {
      pendingRows.push([
        row[col["job_id"]],
        row[col["file_name"]],
        row[col["scheduled_at"]],
        row[col["attempts"]]
      ]);
    } else if (status === "SUCCESS" || status === "PARTIAL_SUCCESS" || status === "FAILED") {
      recentHistory.push([
        row[col["job_id"]],
        row[col["file_name"]],
        status,
        row[col["youtube_status"]],
        row[col["instagram_status"]],
        row[col["facebook_status"]],
        row[col["completed_at"]],
        row[col["post_urls"]],
        row[col["error"]]
      ]);
    }
  }

  var dash = ss.getSheetByName("dashboard") || ss.insertSheet("dashboard");
  dash.clear();

  var progressPct = counts.total > 0 ? ((counts.SUCCESS / counts.total) * 100).toFixed(1) + "%" : "0.0%";
  var remaining = counts.PENDING + counts.PROCESSING + counts.FAILED + counts.PARTIAL_SUCCESS;

  var summaryRows = [
    ["AUTOTUBE MULTIPLATFORM DASHBOARD", "Updated: " + new Date().toLocaleString()],
    ["Metric", "Value"],
    ["Total Videos Received (Active)", counts.total],
    ["Successfully Uploaded (All Platforms)", counts.SUCCESS],
    ["Partial Success", counts.PARTIAL_SUCCESS],
    ["Pending Videos", counts.PENDING],
    ["Currently Processing", counts.PROCESSING],
    ["Failed Videos", counts.FAILED],
    ["Remaining Videos", remaining],
    ["Progress", progressPct]
  ];
  dash.getRange(1, 1, summaryRows.length, 2).setValues(summaryRows);
  dash.getRange(1, 1, 1, 2).setFontWeight("bold");
  dash.getRange(2, 1, 1, 2).setFontWeight("bold").setBackground("#e8f0fe");

  // Pending videos section
  var startRow = summaryRows.length + 2;
  dash.getRange(startRow, 1, 1, 4).setValues([["PENDING VIDEOS", "", "", ""]]).setFontWeight("bold");
  dash.getRange(startRow + 1, 1, 1, 4)
    .setValues([["Job ID", "File Name", "Scheduled At", "Attempts"]])
    .setFontWeight("bold")
    .setBackground("#fef7e0");

  if (pendingRows.length > 0) {
    dash.getRange(startRow + 2, 1, Math.min(pendingRows.length, 30), 4)
      .setValues(pendingRows.slice(0, 30));
  }

  // Recent history section
  var histStart = startRow + Math.min(pendingRows.length, 30) + 4;
  dash.getRange(histStart, 1, 1, 9).setValues([["RECENT PUBLISHING HISTORY", "", "", "", "", "", "", "", ""]]).setFontWeight("bold");
  dash.getRange(histStart + 1, 1, 1, 9)
    .setValues([["Job ID", "File Name", "Status", "YouTube", "Instagram", "Facebook", "Completed At", "Post URLs", "Error"]])
    .setFontWeight("bold")
    .setBackground("#e6f4ea");

  if (recentHistory.length > 0) {
    var latest = recentHistory.slice(-30).reverse();
    dash.getRange(histStart + 2, 1, latest.length, 9).setValues(latest);
  }

  dash.autoResizeColumns(1, 9);
}

function triggerGitHubWorkflow() {
  var props = PropertiesService.getScriptProperties();
  var token = props.getProperty("GITHUB_TOKEN");
  var owner = props.getProperty("GITHUB_OWNER");
  var repo = props.getProperty("GITHUB_REPO");
  var workflowFile = props.getProperty("GITHUB_WORKFLOW_FILE") || "upload.yml";
  var ref = props.getProperty("GITHUB_REF") || "main";

  if (!token || !owner || !repo) {
    SpreadsheetApp.getUi().alert(
      "Missing Script Properties. Please configure GITHUB_TOKEN, GITHUB_OWNER, and GITHUB_REPO in Apps Script Project Settings."
    );
    return;
  }

  var url = "https://api.github.com/repos/" + owner + "/" + repo + "/actions/workflows/" + workflowFile + "/dispatches";
  var options = {
    method: "post",
    contentType: "application/json",
    headers: {
      Authorization: "Bearer " + token,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28"
    },
    payload: JSON.stringify({ ref: ref }),
    muteHttpExceptions: true
  };

  var response = UrlFetchApp.fetch(url, options);
  var code = response.getResponseCode();
  if (code === 204) {
    SpreadsheetApp.getUi().alert("GitHub Actions workflow triggered successfully!");
  } else {
    SpreadsheetApp.getUi().alert(
      "Failed to trigger workflow (HTTP " + code + "): " + response.getContentText()
    );
  }
}
