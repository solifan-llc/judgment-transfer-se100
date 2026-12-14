# Judgment Transfer verification on Lenovo ThinkEdge SE100

[Overview](README_en.md) · [日本語](VERIFICATION_ja.md) · [Architecture](ARCHITECTURE.md)

**1.0.98-se100.54　｜　December 14, 2026　｜　SOLIFAN**

## On-device review

We submitted procedures and case documents to the application on the SE100. We checked the passages selected by the local model and the questions shown to staff. After staff supplied an explanation, we checked which questions remained open.

| Scenario | Observed result |
| --- | --- |
| Hotel reimbursement | The application cited the procedure and receipt when asking for evidence of the amount paid personally and completion of payment. |
| Service invoice | After the reviewer explained the proration method, the application retained the question about proof of delivery without repeating the resolved question. |
| Shipment inspection | A report for another shipment prompted a request for the matching inspection record. |
| Cancelled document | A record showing a completed cancellation put the case on hold even though the case number matched. |
| Approvals and history | Replacing the procedure required fresh approval. Earlier decisions still linked to the documents used at the time. |

We also ran approvals, rule evaluations and history and document lookups while the model was reviewing materials. All five reviews finished, and we confirmed ten distinct decision records in that run.

[Source review tests](acceptance-54/verify-review-quality.py) · [Case checks](acceptance-54/verify-gates-51.py) · [Concurrent operations](acceptance-54/verify-mixed-51.py)

## Public source checks

The public sample agreement, invoice, procedure and receipt retain the fields used for comparison. We checked source references and question generation with a fixed passage selector.

The following tests used Japanese and English test data to check the application logic independently of model inference.

| Test | Outcomes matching the expected result |
| --- | --- |
| [Evidence validity and case matching](acceptance-54/test-evidence-54.py) | 89 cases, 29 cleared and 60 held for review |
| [Document checks across five workflows](acceptance-54/test-field-54.py) | 32 cases, 12 cleared and 20 held for review |
| [Proration and source references](acceptance-54/test-proration-54.py) | 21 checks |
| [Validity periods and negation](acceptance-54/test-validity-52.py) | 66 cases, 21 cleared and 45 held for review |

Additional checks covered [role changes and approvals](acceptance-54/test-access-52.py), [document integrity](acceptance-54/test-original-integrity-54.py) and [rechecking stored documents](acceptance-54/test-recheck-52.py).

## Reproduce a check

From the repository root, verify the public files with the first command. The second runs the proration tests in a Python environment with the [application dependencies](requirements-se100-workspace.lock).

```bash
sha256sum --check --strict PACKAGE.sha256
python3 -B acceptance-54/test-proration-54.py --application .
```
