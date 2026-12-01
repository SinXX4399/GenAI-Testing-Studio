# GenAI Testing Studio

**Automated AI Testing & Evaluation Platform**

Version 1.3 | Python | Streamlit | Softnix GenAI

## Overview

GenAI Testing Studio is a local web application designed to automate batch question testing for AI models and AI Experts, with dedicated support for Softnix GenAI.

Instead of manually submitting questions one by one, users can import questions directly from an Excel file, automatically send them to an AI service, collect responses, extract references, monitor performance, and export structured testing results.

The application helps QA teams, AI developers, and knowledge management teams reduce repetitive tasks and improve AI testing efficiency.

## Key Features

- **Automated Batch Testing** — Automatically submit multiple questions from an Excel workbook.
- **Excel Integration** — Import questions and export structured testing results.
- **Multiple API Support** — Supports Softnix Default API and OpenAI-compatible API.
- **Real-time Monitoring** — Track testing progress, successful requests, errors, and remaining questions.
- **Automatic Reference Extraction** — Separate references from AI-generated answers.
- **Source Document Tracking** — Collect document names returned by the API.
- **Response Time Tracking** — Measure the processing time of each question.
- **Token Usage Tracking** — Record input, output, and total token usage when available.
- **Start, Stop & Resume** — Control the testing process within the current session.
- **Retry Failed Requests** — Retry questions that encountered errors.
- **Automatic Checkpoints** — Save testing results locally after each completed request.
- **Detailed Error Reporting** — Inspect HTTP status codes and API error details.

## System Requirements

- Windows 10 / 11
- Python 3.10 or later
- Git
- Internet connection
- Valid API Key
- Visual Studio Code (recommended)

No local LLM, dedicated GPU, Docker, or cloud hosting is required.

## Installation

### 1. Clone the repository

Open PowerShell or the VS Code terminal.

```powershell
git clone https://github.com/SinXX4399/GenAI-Testing-Studio.git
cd GenAI-Testing-Studio
```

### 2. Create a virtual environment

```powershell
python -m venv .venv
```

### 3. Install dependencies

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 4. Launch the application

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

### 5. Access the application

Open your web browser and navigate to:

**http://127.0.0.1:8501**

Keep the terminal running while using the application.

## How to Use

### Step 1: Configure the API connection

For Softnix GenAI, use the following configuration:

| Parameter | Value |
|---|---|
| API Type | Softnix Default API |
| API Endpoint | https://genai.softnix.ai/external/api/chat-messages |
| API Key | Your Softnix GenAI API Key |
| Identity Key | testing-studio |
| Request Timeout | 300 seconds |
| Request Delay | 1 second |

The API Key can be obtained from the API settings page in Softnix GenAI.

### Step 2: Prepare an Excel file

Create an Excel workbook (.xlsx) containing the questions you want to test.

Example:

| ID | Question |
|---|---|
| 1 | What is artificial intelligence? |
| 2 | What is Retrieval-Augmented Generation? |
| 3 | What is the difference between AI and Machine Learning? |

Additional columns are allowed. Users can select the worksheet and question column directly from the application.

### Step 3: Start automated testing

1. Upload the Excel workbook.
2. Select the worksheet.
3. Select the question column.
4. Click **Start new test**.
5. Monitor the testing progress.

The application automatically submits each question, waits for the response, records the results, and proceeds to the next question.

### Step 4: Review the results

Use the dashboard to inspect individual questions, AI-generated answers, extracted references, source documents, and error details.

### Step 5: Export results

Click **Export Excel** to download the testing results.

Automatic checkpoints are also stored in the local `results/` directory.

## Output Data

| Column | Description |
|---|---|
| question | Original question |
| answer | AI answer with the detected reference section removed |
| references | References extracted from the AI answer |
| source_documents | Document names returned by the API |
| raw_answer | Original, unprocessed AI answer |
| seconds | Response time in seconds |
| status | Testing status |
| error | Error details |
| http_status | HTTP response status code |
| service_name | AI Expert or service name |
| model_name | LLM used for processing |
| citations | Raw citation and tool-output data |
| conversation_id | Conversation identifier |
| message_id | Message identifier |
| input_tokens | Input token usage |
| output_tokens | Output token usage |
| total_tokens | Total token usage |

## Automatic Reference Extraction

The application uses regular expressions to separate explicit reference sections from AI-generated answers without making additional LLM requests.

Supported reference headings include:

- อ้างอิง
- แหล่งอ้างอิง
- เอกสารอ้างอิง
- แหล่งที่มา
- References
- Sources
- Citations

AI-generated references and API-provided source documents are stored separately to support manual verification and hallucination analysis.

## System Architecture

```text
Excel Workbook
      |
      v
GenAI Testing Studio
      |
      v
Python API Client
      |
      v
Softnix GenAI / OpenAI-Compatible API
      |
      v
Response & Reference Extraction
      |
      v
Local Results & Excel Export
```

## Technology Stack

| Technology | Purpose |
|---|---|
| Python | Application backend |
| Streamlit | Web user interface |
| Pandas | Excel data processing |
| OpenPyXL | Excel export |
| Requests | HTTP API integration |
| Regex | Reference extraction |
| Threading | Background batch processing |

## Updating the Application

To download the latest version, stop the running application and execute:

```powershell
git pull origin main
.\.venv\Scripts\python.exe -m py_compile app.py
.\.venv\Scripts\python.exe -m streamlit run app.py
```

## Security & Privacy

- The application runs locally on the user's computer.
- API Keys are not intentionally saved to disk by the application.
- Excel workbooks and testing results are stored locally.
- Individual questions are transmitted to the configured AI service for processing.
- Sensitive data, credentials, and testing results should never be committed to GitHub.
- Users should only connect to trusted and authorized API endpoints.

## Current Limitations

- Questions are processed sequentially.
- Resume is supported within the current application session.
- Automatic answer accuracy scoring is not yet implemented.
- Reference extraction depends on recognizable reference headings.
- Extracted references are not automatically verified for factual or legal accuracy.
- Excel cells are subject to a maximum length of 32,767 characters.

## Development Roadmap

- Parallel batch testing
- API connection testing
- Automatic model discovery
- Expected answer comparison
- AI-powered answer evaluation
- Hallucination detection
- Citation accuracy evaluation
- Multi-model comparison
- Resume from saved checkpoints
- Performance analytics dashboard
- Testing history management

## Project Objective

To simplify and accelerate AI quality assurance by transforming repetitive manual testing into an automated, measurable, and structured testing workflow.

**Less manual testing. More meaningful AI evaluation.**

