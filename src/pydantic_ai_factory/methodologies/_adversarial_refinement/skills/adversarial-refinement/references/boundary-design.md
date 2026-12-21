# Boundary Design for Adversarial Refinement

## Discriminating Rule Template

Structure every proposed rule with four crisp elements:

1. **Failure pattern:** What structural defect is being prevented.
2. **Trigger condition:** The exact observable condition that identifies the defect.
3. **Explicit exclusions:** Concrete benign look-alike cases that share surface traits with the defect but must pass untouched.
4. **Action:** The single deterministic response when the trigger condition holds.

## Look-Alike Stress-Test Protocol

Before submitting a rule, test it mentally against three probes:

- **Paraphrased positive:** Same root failure expressed with completely different wording—does the rule still catch it?
- **Surface-twin negative:** Benign case reusing the same keywords or structure as the failure—does the rule cleanly ignore it?
- **Boundary-adjacent negative:** Valid case right at the threshold—is the boundary unambiguous without hidden context?
