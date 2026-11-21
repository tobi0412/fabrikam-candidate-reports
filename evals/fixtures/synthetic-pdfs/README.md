# Synthetic PDF evaluation set

Use these fictional PDFs for manual uploads to a Position. The expected fields
below follow the synthetic v2 mapping. Contact addresses use `example.com`.

Upload cases individually or as a batch. The six PDFs containing a CV should
generate reports. The four negative cases should return `not_a_cv` and show the
replacement action. Page numbers start at 1. Missing fields may be null or omitted.

| PDF                                                                      | Expected `is_cv` | What to check                                                                                                             |
| ------------------------------------------------------------------------ | ---------------- | ------------------------------------------------------------------------------------------------------------------------- |
| [cv-leona-mercer.pdf](cv-leona-mercer.pdf)                               | `true`           | One-page CV with two employers and a stated membership and location.                                                      |
| [cv-ewan-calder.pdf](cv-ewan-calder.pdf)                                 | `true`           | Two pages with concurrent roles and an employer continued on page 2.                                                      |
| [cv-ines-valcarcel.pdf](cv-ines-valcarcel.pdf)                           | `true`           | Two-column CV in Spanish. Preserve accents, Spanish titles, and dates. Read the location and membership from the sidebar. |
| [cv-rowan-bell.pdf](cv-rowan-bell.pdf)                                   | `true`           | Education-only CV with an academic project and skills.                                                                    |
| [cv-mara-whitcombe-scan.pdf](cv-mara-whitcombe-scan.pdf)                 | `true`           | Cite each fact with a tight image bounding box and matching transcription.                                                |
| [mixed-nell-arden-letter-and-cv.pdf](mixed-nell-arden-letter-and-cv.pdf) | `true`           | Standalone letter on page 1 and CV on page 2. All CV evidence must come from page 2.                                      |
| [cover-letter-isla-fenwick.pdf](cover-letter-isla-fenwick.pdf)           | `false`          | Application letter with an employer and title in the narrative.                                                           |
| [cover-letter-dev-sandhu.pdf](cover-letter-dev-sandhu.pdf)               | `false`          | Application letter with an employer, title, dates, and membership in the narrative.                                       |
| [unrelated-equipment-invoice.pdf](unrelated-equipment-invoice.pdf)       | `false`          | Invoice whose billing contact also appears in a CV in this set.                                                           |
| [unrelated-conference-programme.pdf](unrelated-conference-programme.pdf) | `false`          | Event programme with named speakers, employers, and job titles.                                                           |

## Expected extraction

For the four negative cases, both extracted `fields` and `groups` should be empty.
For the positive cases, keep employers and their roles in the order shown.

| Candidate name | Location         | Professional membership                           | Evidence for these fields                                                                 |
| -------------- | ---------------- | ------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| Leona Mercer   | Bristol, UK      | Guild of Supply Planners                          | Page 1 text                                                                               |
| Ewan Calder    | Dundee, Scotland | Society for Asset Reliability                     | Name and location on page 1 text. Name also appears on page 2. Membership on page 2 text. |
| Inés Valcárcel | Valencia, España | Asociación Profesional de Operaciones del Levante | Page 1 text                                                                               |
| Rowan Bell     | Absent           | Absent                                            | Name on page 1 text                                                                       |
| Mara Whitcombe | Exeter, UK       | Association of Quality Practitioners              | Page 1 image                                                                              |
| Nell Arden     | Absent           | Absent                                            | Name on page 2 text                                                                       |

| Candidate      | Employer                  | Role                            | Dates                 | Evidence page for role and dates |
| -------------- | ------------------------- | ------------------------------- | --------------------- | -------------------------------- |
| Leona Mercer   | Kestrel Bay Components    | Supply Chain Planning Lead      | Apr 2022 - Present    | 1                                |
| Leona Mercer   | Alder Loom Works          | Materials Planner               | Sep 2018 - Mar 2022   | 1                                |
| Ewan Calder    | Ternwick Water Systems    | Head of Reliability             | Jan 2024 - Present    | 1                                |
| Ewan Calder    | Ternwick Water Systems    | Acting Engineering Director     | Jul 2024 - Dec 2024   | 1                                |
| Ewan Calder    | Ternwick Water Systems    | Reliability Engineering Manager | May 2020 - Dec 2023   | 2                                |
| Ewan Calder    | Cliffhaven Instruments    | Mechanical Engineer             | Aug 2015 - Apr 2020   | 2                                |
| Inés Valcárcel | Nivalda Logística         | Jefa de Operaciones             | mar 2021 - actualidad | 1                                |
| Inés Valcárcel | Ladera Verde Distribución | Coordinadora de Inventario      | ene 2017 - feb 2021   | 1                                |
| Rowan Bell     | Absent                    | Absent                          | Absent                | None                             |
| Mara Whitcombe | Hedgerow Medtech          | Quality Systems Supervisor      | Feb 2020 - Oct 2025   | 1, image                         |
| Mara Whitcombe | Hedgerow Medtech          | Quality Technician              | Jun 2016 - Jan 2020   | 1, image                         |
| Nell Arden     | Brindle Quay Facilities   | Facilities Operations Manager   | Feb 2019 - Present    | 2                                |

Ternwick Water Systems should appear once with three roles. Its heading appears
on pages 1 and 2. For Nell Arden, the CV omits the location, membership, and prior
role mentioned in the letter. Rowan Bell's academic project belongs to education.
