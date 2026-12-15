# Cat-toxicity source extraction

`extract_findings.py` reads the FDA's [cat and lily guidance](https://www.fda.gov/animal-veterinary/animal-health-literacy/lovely-lilies-and-curious-cats-dangerous-combination)
and the CC BY veterinary review by [Bertero, Fossati, and Caloni (2020)](https://www.frontiersin.org/journals/veterinary-science/articles/10.3389/fvets.2020.00487/full),
DOI `10.3389/fvets.2020.00487`. It joins explicit findings to the default
SigLIP2 bundle's class mapping and writes `findings.json`.

The catalog covers all 23 labels in the `20261215T115750Z-df59b9cb` SigLIP2
release. It records 17 known risks and 6 plants listed as non-toxic. Each entry
links to its evidence, including the [ASPCA cat plant listings](https://www.aspca.org/pet-care/animal-poison-control/cats-plant-list)
where applicable. Recognized labels without a catalog entry return an unknown
toxicity finding. `reported_non_toxic` means the cited source lists the plant as
non-toxic to cats. Review the linked ASPCA listings before refreshing the curated
findings in `add_aspca_findings.py`, then run:

```bash
python3 toxicity/add_aspca_findings.py
```

This updates `findings.json` and the backend's bundled copy. Rebuild the backend image after changing the catalog.

```bash
python3 toxicity/extract_findings.py
```

For repeatable offline runs, supply downloaded pages:

```bash
python3 toxicity/extract_findings.py \
  --fda-html /path/to/fda.html \
  --review-html /path/to/frontiers.html
```

The script records only sections with specific wording that supports a known
risk. It marks every unmatched model class `unknown`; `unknown` does **not**
mean non-toxic. If a source layout or its expected wording changes, the script
fails before writing a new catalog so the change can be reviewed.

`source_date` is the FDA content date or the review's publication date.
`review_date` records the source check, and `review_method` indicates whether
the entry was curated or came from automated extraction. `human_review_date`
records a human review when one is documented. The file is research input,
and the findings do not establish that a plant is safe to eat.
`class_mapping_sha256` identifies the exact ordered label list used for the
extraction; rerun the script when the active SigLIP2 class mapping changes.
The extractor preserves records with `review_method: "manual_entry"` by exact
class name when the class order changes.

## Local PHP editor

Start the editor on the local computer only:

```bash
php -S 127.0.0.1:8090 -t toxicity
```

Open `http://127.0.0.1:8090/editor.php`. Choose one plant, enter a finding,
source name and HTTPS URL, summary, and the date you checked that source.
Saving replaces that plant's evidence with the form's single source. An
`unknown` finding clears its evidence. The editor records `manual_entry` and
the date you entered; this is **not** a claim of veterinary verification.
The editor accepts only loopback requests, uses a form token, checks for file
changes before saving, and replaces the JSON file atomically.

FDA website material is generally [public domain unless otherwise noted](https://www.fda.gov/about-fda/about-website/website-policies).
The veterinary review is [CC BY 4.0](https://www.frontiersin.org/journals/veterinary-science/articles/10.3389/fvets.2020.00487/full),
which requires credit to the authors and original publication when reused.
