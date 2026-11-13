# The pages for your inspection

**Repairing has stopped and the promotion is unapproved.**  The renders of the 13 pages the
assessment first flagged are below, so you can look at them directly: the file, the physical page,
the rendered image, the exact finding and the note that carries it.

| page | source page | render | the finding | the note that carries it |
| --- | --- | --- | --- | --- |
| `2b0b47fc02f5-p0004` | CMM_L6.pdf physical page 4 | `inspect/CMM_L6_p4.png` | Title: 'Motor Unit' at the top of the page; Diagram showing a motor unit with spinal cord, motor neuron cell body, nerve, motor unit 1, motor unit 2, motor neuron axon, axon terminals at neuromuscular junctions, muscle, and muscle fibers | verdict: INCOMPLETE |
| `3361d1c12d07-p0011` | CMM_L7.pdf physical page 11 | `inspect/CMM_L7_p11.png` | Title text 'ON THE RELATIONS BETWEEN THE DIRECTION OF TWO-DIMENSIONAL ARM MOVEMENTS AND CELL DISCHARGE IN PRIMATE MOTOR CORTEX'; Author names; Year '1981'; All raster plots and time axes (-500 to 1000 MSEC); Directional movement star diagra | verdict: INCOMPLETE |
| `3361d1c12d07-p0014` | CMM_L7.pdf physical page 14 | `inspect/CMM_L7_p14.png` | Title 'Population Coding' at the top; Left table showing population coding values for direction 90; Right table showing population coding values for direction 80; Boxed text 'For 90 degrees = 95 + 95 = 190' | verdict: INCOMPLETE |
| `3361d1c12d07-p0015` | CMM_L7.pdf physical page 15 | `inspect/CMM_L7_p15.png` | Title 'Population Coding'; Left table with direction and firing strength for 90 degrees; Right table with direction and firing strength for 80 degrees; Red-bordered calculation box 'For 90 degrees = 95 + 95 = 190'; Red-bordered calculation  | verdict: INCOMPLETE |
| `3c2abb30535b-p0002` | CMM_L5.pdf physical page 2 | `inspect/CMM_L5_p2.png` | Title: Assignment 1; Bullet: For both PSY305/508; Bullet: Assignment 1: Deadline: 11th September; Bullet: Introduction; Bullet: Review; Bullet: Conclusion on the basis of review and future application; Bullet: 500 words: Strict deadline; Bu | verdict: INCOMPLETE |
| `3c2abb30535b-p0013` | CMM_L5.pdf physical page 13 | `inspect/CMM_L5_p13.png` | Title: 'Passive tension: Recoil tension'; Graph showing Human forearm flexors muscle tension vs change in length with Active + passive, Active, and Passive curves; Control Zone shaded area and physiological range axis markers; Speaker icon; | verdict: INCOMPLETE |
| `3e1a854b076d-p0005` | CMM_L2.pdf physical page 5 | `inspect/CMM_L2_p5.png` | Title 'Psychology' at the top center of the page; Flowchart sequence 'Study of Mind' -> 'Study of Behaviour' -> 'Psychophysics'; Label 'Technologies' and its downward arrow; Definition 'Cognitive Science: Interdisciplinary study of mind and | verdict: INCOMPLETE |
| `7da666ec02e1-p0002` | CMM_L3.pdf physical page 2 | `inspect/CMM_L3_p2.png` | Action potential graph with voltage/time axes and associated labels (Top left / middle left); Electrophysiological trace diagram with red pulse (Top right); Title "Action Potential" (Top center); Subtitle/heading "Language of brain" (Bottom | verdict: INCOMPLETE |
| `7da666ec02e1-p0006` | CMM_L3.pdf physical page 6 | `inspect/CMM_L3_p6.png` | Heading text: 'fMRI(functional Magnetic Resonance Imaging)'; Photograph showing a patient in an fMRI scanner with staff; Red text: 'Measures brain activity associated with blood flow.' | verdict: INCOMPLETE |
| `7da666ec02e1-p0016` | CMM_L3.pdf physical page 16 | `inspect/CMM_L3_p16.png` | Title 'The motor pathway' at the top; Panel label '(A)'; Illustration of head, brain, arm, and cup with motor and sensory pathways; Numbered steps 1 through 8 with their accompanying text boxes; Labels 'Motor nerve' and 'Sensory nerve'; URL | verdict: INCOMPLETE |
| `ad15a52eb83c-p0005` | CMM_L8.pdf physical page 5 | `inspect/CMM_L8_p5.png` | Title 'Hemi-spatial Neglect'; Introductory paragraph defining hemineglect / unilateral neglect; Copying section with Model and Patient's copy drawings (clock, house, flower); Spontaneous drawing section with face 'a' and clock drawing; Defi | verdict: INCOMPLETE |
| `ad15a52eb83c-p0009` | CMM_L8.pdf physical page 9 | `inspect/CMM_L8_p9.png` | Title text 'Walking Gait' at the top; Walking section label and photo; Limping section label and photo; Galloping section label and image; Trotting section label and photo; Highlighted text box 'Way of walking' inside red border | verdict: INCOMPLETE |
| `ad15a52eb83c-p0021` | CMM_L8.pdf physical page 21 | `inspect/CMM_L8_p21.png` | The entire page title, diagrams, labels, and images are omitted because the notes contain no claims about this page. | verdict: INCOMPLETE |

## The whole set, from the result files

- 171 pages assessed, 116 SUPPORTED, 55 not
- the pre-repair proposals are intact: every repair attempt is a NEW '-r1'/'-r2' id, so the
  earlier, longer notes still exist in the stage and can be restored as the candidates
- `python3 assess_prose_notes.py --use-pre-repair --limit 40` re-assesses the pre-repair notes
  (the ones the promotion set names) when the route's failed-attempt window has cleared

**Nothing was published.**  The live vault was only read; the promotion stays unapproved;
the legacy live route stays the default.
