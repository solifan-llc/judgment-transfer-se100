# Judgment Transfer for Lenovo ThinkEdge SE100

**SOLIFAN**　·　[日本語](README_ja.md)　·　[Walkthrough](README-SE100-Workspace-EN.md)　·　[Architecture](ARCHITECTURE.md)　·　[Verification](VERIFICATION.md)

**Which parts of a workflow can a team automate, and where does it still need a person’s judgment?**

Judgment Transfer helps teams turn staff expertise into documented business requirements. It reads procedures and case files on the SE100, identifies relevant passages and asks staff about missing details. Staff can explain how they handle exceptions by typing or speaking. A responsible reviewer approves the resulting criteria.

The team can then run **the same cases before and after the explanation**. Each result links back to the supporting documents and the version of the criteria used.

## Two hotel statements, both paid in full

Two employees claim ¥18,600 each. The hotel has received its money in both cases. What the reviewer needs to establish is how much each employee paid personally.

The reviewer explains that a receipt in the employee’s name is acceptable when the guest and dates match the approved trip and the employee’s completed payment matches the claim. Applying those criteria changes just one of the four cases.

| Claim | Evidence | Original procedure | After approval of the criteria |
| --- | --- | --- | --- |
| Terumi In · ¥16,400 | Company receipt and proof of personal payment | Send to manager | Send to manager |
| Noboru Rei · ¥18,600 | Personal receipt with a completed card payment in Rei’s name | Refer the receipt to the expense team | **Send to manager** |
| Ai Ei · ¥18,600 | Statement omits the payer and personal payment amount | Request payment details | Request payment details |
| Eiji Shinku · ¥21,600 | Claim includes a company prepayment | Request a correction | Request a correction |

The manager decides whether to approve reimbursement.

[Four-claim walkthrough in Japanese (PDF)](app/web/demo/jp-travel-stage-guide.pdf) · [Source documents and reviewer’s explanation](app/fixtures/domestic_expense/demo.json)

## A first-month invoice

A [service agreement](app/fixtures/demo_materials/contract.pdf) runs from November 16 through April 30. It specifies a monthly fee of ¥90,000 before tax and prorates the first month. The [November invoice](app/fixtures/demo_materials/november_invoice.pdf) is for ¥45,000 before tax.

The reviewer explains that the calculation uses calendar days, counts both endpoints and rounds down to whole yen. Fifteen days out of thirty account for the invoiced amount. The agreement also requires delivery before invoicing. **The team can reuse the calculation rule. It still needs evidence of delivery for each invoice.**

## How the SE100 processes a case

OpenVINO GenAI runs Qwen2.5-7B-Instruct INT4 on the SE100 CPU to select passages, extract facts and propose criteria. Judgment Transfer checks the references against the originals and builds questions for staff. Once a reviewer approves the criteria, a rule engine evaluates the confirmed facts without calling the language model. The SE100 stores the documents, approvals and case history on the organization’s network.

## Choosing a deployment

The Google Cloud and SE100 implementations share the same approach to source-backed criteria, approval and before-and-after comparison. The Google Cloud workspace uses Gemini on Vertex AI to review source material. The SE100 implementation performs source review, approved-rule evaluation and record storage on the SE100 within the organization's network. SOLIFAN works with each organization to determine the deployment and operating conditions appropriate for its workflow and information-handling requirements.

[Google Cloud edition](https://github.com/solidfdn/judgment-transfer) · [Google Cloud development record](https://www.solid-fdn.co.jp/en/readinessops/judgment-transfer-development.html)

[Application source](app/) · [Verification code](acceptance-54/) · [Discuss your workflow with SOLIFAN](README-SE100-Application-EN.md)

SE100 edition `1.0.98-se100.54`
