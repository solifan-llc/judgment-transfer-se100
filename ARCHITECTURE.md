# Judgment Transfer architecture

**Lenovo ThinkEdge SE100 edition　｜　1.0.98-se100.54**

[English guide](README_en.md) · [日本語](ARCHITECTURE_ja.md) · [Developer Q&A in Japanese](FAQ_ja.md) · [Verification](VERIFICATION.md)

Judgment Transfer helps teams turn written procedures and staff expertise into explicit decision criteria. **The on-device model identifies candidate passages. Judgment Transfer checks them against the originals.** Once a responsible reviewer approves the criteria, a rule engine applies them to each case and proposes the next action or puts the case on hold.

## Deployment on the local network

```mermaid
flowchart TB
    PC["Browser for staff and approvers"]
    subgraph HOST["Lenovo ThinkEdge SE100"]
        SSH["SSH server"]
        subgraph JT["Judgment Transfer"]
            WEB["Web application · Gunicorn / Flask"]
            AI["On-device inference · OpenVINO GenAI"]
            CHECK["Source checks and follow-up questions"]
            RULE["Evaluation of approved rules"]
        end
        DATA[("Originals, versions, approvals and decisions")]
    end
    PC <-->|"SSH tunnel over the LAN"| SSH
    SSH <-->|"Unix socket"| WEB
    WEB -->|"Review and drafting"| AI
    AI -->|"Candidates"| CHECK
    WEB -->|"Sources and staff explanations"| CHECK
    WEB -->|"Approved rules and case facts"| RULE
    CHECK --> DATA
    RULE --> DATA
    DATA -->|"History and citations"| WEB
    classDef client fill:#F8F9FB,color:#2E426B,stroke:#2E426B
    classDef service fill:#F8F9FB,color:#244E95,stroke:#244E95
    classDef inference fill:#F9F8FB,color:#5D4A8A,stroke:#5D4A8A
    classDef storage fill:#FBFAF8,color:#956B24,stroke:#956B24
    class PC,SSH client
    class WEB,CHECK,RULE service
    class AI inference
    class DATA storage
```

In the standard deployment, a Windows client connects to the SE100 over the local network. The host SSH server forwards requests to the web application through a Unix socket. Systemd isolates the application in a private network namespace. At startup, the launcher checks that only the loopback interface is visible to the application.

With models and dependencies in place, the SE100 handles document processing, inference, rule evaluation and record storage locally. Staff use the browser to view the originals and results. [Discuss your workflow with SOLIFAN](README-SE100-Application-EN.md) · [Operator guide](README-SE100-Workspace-EN.md)

## From source material to a follow-up question

| Stage | How it works |
| --- | --- |
| 1. Read the originals | References point to lines in text files, pages in text PDFs, original images or time ranges in recordings. OCR captures text in images and video frames. Speech recognition transcribes recorded audio. [File handling](app/adapters/evidence.py) · [Media processing](app/adapters/local_media.py) |
| 2. Select candidate passages | For a standard initial review, OpenVINO GenAI runs **Qwen2.5-7B-Instruct INT4** on the CPU. The model selects passage numbers for the scope, required facts, sequence of actions, decision criteria, exceptions and completion. If it finds no supporting passage for a topic, it returns zero. [On-device inference](app/adapters/local_ov.py) |
| 3. Verify the evidence | The application checks the source version, location and quotation. It excludes unverifiable statements from the evidence used for decisions. [Source locations](app/adapters/source_locations.py) · [Review validation](app/requirements_review.py) |
| 4. Ask staff for clarification | The application compares explicit requirements in the procedure with the case documents. It builds questions when the relevant checks identify gaps or conflicting statements. A staff member’s explanation becomes a source for the next review. [Question logic](app/review_questions.py) |

### Example · Two hotel bills, two different policy lines

In the travel expense demo, both folios show **¥18,600** and a settled balance. When asked to locate the relevant policy lines, the on-device model reads the amount charged to the employee’s card and whether that payment was completed. The application checks both values against the original folio lines and the recorded case facts. It then applies the original procedure to select the relevant policy line.

| Employee | Evidence of personal payment | Next action under the original procedure |
| --- | --- | --- |
| Noboru Rei | Cardholder identified, ¥18,600 paid, payment complete | Line 6. Ask the expense reviewer how to handle a receipt in the employee’s name. |
| Ai Ei | Cardholder, amount and payment status unspecified | Line 4. Ask the employee for an additional payment statement. |

The expense reviewer explains when a receipt in the employee’s name can be accepted. Once the responsible reviewer approves those conditions, only Noboru Rei’s claim moves to the manager for approval. The manager retains the final decision on reimbursement.

[Folio verification and policy line selection](app/domestic_question.py) · [Travel expense rules](app/domestic_expense.py)

## Approval and case evaluation

- **Drafting and approval.** The on-device model also assists with field extraction and drafting decision criteria. The application can read explicit labels and values directly from the source. Staff review the draft alongside the originals. Approval is tied to the proposal and the source versions reviewed. [Approval logic](app/responsible_approval.py)
- **Rule evaluation.** The engine evaluates the approved rules in priority order using confirmed case facts and the initial state. It holds the case if a required value is unknown or actions conflict at the same priority. This step makes no language model calls. [Execution](app/approved_execution.py) · [Evaluation logic](app/core/models.py)
- **Checking two originals.** This feature supports a single approved rule requiring equality across all paired fields. It checks document presence, case identity, record validity and field equality separately. For example, a matching identifier does not trigger a routing proposal when the record shows a completed cancellation. [Field mapping](app/original_bindings.py) · [Record validity](app/review_validity.py) · [Revision history](app/original_cases.py)

## Storage and review

The SE100 stores originals and decision records locally. At startup, the application verifies all registered originals and processed media. During operation, it rechecks new or changed files before saving changes and during readiness checks. If it detects an inconsistency in the ledger or originals, it stops accepting new work. [Storage checks](app/storage/workspace_guard.py)

Replacing a procedure requires approval of the criteria for the new version. Prior decisions retain references to the versions and originals used at the time. When the application can identify a claim amount or hold reason directly in a saved comparison, it answers the query without invoking the language model. [Comparison](app/comparison.py) · [Record lookup](app/comparison_answer.py)
