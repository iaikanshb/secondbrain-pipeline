# Promotion review - the diff of every existing target

READ-ONLY review artifact: the per-target unified diff of every target
that a promotion would REPLACE.  The 124 absent targets have no diff (they
are new files); their content is in the course area's `stage/proposals/`.
**Nothing has been promoted.**

| target | stage | promotion requirement |
| --- | --- | --- |
| `01-Notes/The Degrees of Freedom Problem.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |
| `01-Notes/The Sequencing and Timing Problem.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |
| `01-Notes/The Perceptual-Motor Integration Problem.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |
| `01-Notes/Mirror Neurons.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |
| `01-Notes/Motor Unit.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |
| `01-Notes/Nervous and Muscular System.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |
| `01-Notes/Action Potential.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |
| `04-Practice/CMM L2 Practice.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |
| `04-Practice/CMM L5 Practice.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |
| `04-Practice/CMM L4 Practice.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |
| `04-Practice/CMM L3 Practice.md` | live | the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced |

## The diffs

### `01-Notes/The Degrees of Freedom Problem.md`

- proposal: `CMM-0aafdbce-003-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/01-Notes/The Degrees of Freedom Problem.md
+++ proposal/01-Notes/The Degrees of Freedom Problem.md
@@ -1,41 +1,237 @@
----
-title: The Degrees of Freedom Problem
-type: note
-course: CMM
-tags:
-- biomechanics
-- degrees-of-freedom
-- joints
-- kinematics
-- kinetics
-- many-to-one-mapping
-- motor-cognition
-- motor-control
-- redundancy
-- synergies
-source:
-- CMM_L3.pdf
-- CMM_L4.pdf
-created: '2026-09-19'
-status: clean
-updated: '2026-10-19'
-verified: '2026-10-19'
-aliases:
-- Degrees of Freedom Synergy, Mechanics, Efficiency
-audited: '2026-10-19'
----
-
-## Degrees of freedom in motor control
-
-Degrees of freedom are independent ways a system can vary. A multi-joint limb can reach the same endpoint through many joint configurations, muscle activations, and trajectories. The problem is how a controller selects and coordinates one suitable solution for the task.
-
-Redundancy can support flexibility and compensation, rather than being only waste. Constraints, biomechanics, learned coordination, and task goals reduce the search. A count of anatomical joints is not automatically the number of independent task variables.
-
-**Synergies** coordinate elements so that variation among them preserves a task outcome. **Mechanics** can provide stable/passive movement tendencies. **Efficiency** concerns costs such as effort/energy or task performance. These are complementary principles rather than three universally fixed numerical reductions of DOF.
-
-See [[Synergies in Motor Control]], [[Mechanics and Efficiency of Movement]], and [[Three Problems of Motor Control]].
-
```

### `01-Notes/The Sequencing and Timing Problem.md`

- proposal: `CMM-0aafdbce-006-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/01-Notes/The Sequencing and Timing Problem.md
+++ proposal/01-Notes/The Sequencing and Timing Problem.md
@@ -1,36 +1,94 @@
----
-title: The Sequencing and Timing Problem
-type: note
-course: CMM
-tags:
-- action-slips
-- coarticulation
-- motor-cognition
-- motor-control
-- sequencing
-- spoonerisms
-- timing
-source:
-- CMM_L3.pdf
-- CMM_L4.pdf
-created: '2026-09-19'
-status: clean
-updated: '2026-10-19'
-verified: '2026-10-19'
-aliases:
-- Spoonerisms, Action Slips, and Coarticulation
-audited: '2026-10-19'
----
-
-## Sequencing, timing, and coarticulation
-
-Complex actions require components to occur in the right order and at the right times. Speech, typing, guitar playing, and walking involve overlapping preparation/execution rather than isolated movements performed one after another.
-
-A **spoonerism** exchanges sound segments, as in the lecture's “roaring pain” for “pouring rain.” An **action slip** is an unintended action-selection or sequencing error. **Coarticulation** means the form of one component is influenced by neighboring components; articulators or fingers may prepare upcoming elements before the current one is finished.
-
-These examples separate knowing the components from organizing their order and timing. See [[Three Problems of Motor Control]], [[Information Processing Stages]], and [[Motor Skill Learning]].
-
-## Sources
-
-- [[CMM_L3.pdf#page=26|CMM_L3.pdf, PDF pp. 26, 27]]
-- [[CMM_L4.pdf#page=6|CMM_L4.pdf, PDF pp. 6, 7]]
+{
```

### `01-Notes/The Perceptual-Motor Integration Problem.md`

- proposal: `CMM-0aafdbce-008-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/01-Notes/The Perceptual-Motor Integration Problem.md
+++ proposal/01-Notes/The Perceptual-Motor Integration Problem.md
@@ -1,38 +1,62 @@
----
-title: The Perceptual-Motor Integration Problem
-type: note
-course: CMM
-tags:
-- closed-loop-control
-- feedback-control
-- motor-cognition
-- motor-control
-- open-loop-control
-- perceptual-motor
-- servo-mechanism
-source: CMM_L4.pdf
-created: '2026-09-19'
-status: clean
-audited: '2026-10-19'
----
-
-## The Perceptual-Motor Integration Problem
-
-
-The third of the [[Three Problems of Motor Control]] (alongside [[The Degrees of Freedom Problem]] and [[The Sequencing and Timing Problem]]): **how are perception and motor control combined?** It is the motor endpoint of the perception → decision → action chain in [[Information Processing Stages]].
-
-**Perception → movement.** Perception supplies the input that movement control acts on. Fast movements unfold in two phases:
-
-- a **rapid ballistic phase** — launched and running too quickly for sensory feedback to influence it;
-- a **slower corrective phase** — remaining error is sensed and corrected.
-
-**Servo mechanism.** The corrective machinery is a servo mechanism: errors are corrected through a **negative feedback loop** — the observed outcome is compared against the intended one, and the discrepancy drives a correction. In the block diagram, the input (a reference signal) enters a summing junction and drives the plant, which produces an output; a feedback loop returns the output to the summing junction, where it is subtracted from the reference signal, so control acts on the resulting error. This yields two control modes:
-
-- **Closed-loop control** — feedback (perceptual and proprioceptive) is used to regulate the movement while it runs; slower, but able to correct errors (the corrective phase).
-- **Open-loop control** — the movement runs from a pre-set command with no feedback in the loop; fast, but blind to disturbances (the ballistic phase).
-
-The open-loop/feedforward side of this — and how the brain keeps self-produced sensations separate from world-produced ones — continues in [[Feedforward Control]]; the converse direction, movement shaping perception, in [[Movement Enhances and Informs Perception]].
-
-## Sources
-
```

### `01-Notes/Mirror Neurons.md`

- proposal: `CMM-0aafdbce-016-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/01-Notes/Mirror Neurons.md
+++ proposal/01-Notes/Mirror Neurons.md
@@ -1,32 +1,53 @@
----
-title: Mirror Neurons
-type: note
-course: CMM
-tags:
-- action-observation
-- learning
-- mirror-neurons
-- motor-cognition
-- motor-control
-- neurons
-source:
-- CMM_L4.pdf, CMM_bhi007 1243..1249 - Calvo-Merino, Glaser, Grezes, Passingham, & Haggard, 2005.pdf
-created: '2026-09-19'
-status: clean
-updated: '2026-10-19'
-verified: '2026-10-19'
-audited: '2026-10-19'
----
-
-A **mirror neuron** responds during performance of an action and observation of a related action. Such cells were identified through single-neuron recordings; overlapping fMRI activation during observation and execution does not by itself identify individual mirror neurons.
-
-The lecture discusses proposed roles in action understanding, observational learning, and empathy. These are hypotheses with different levels of evidence, not functions proved by the definition.
-
-Calvo-Merino et al. (2005) compared ballet dancers, capoeira dancers, and controls watching dance movements. Greater responses for movements in the observer's trained repertoire support an effect of expertise on action-observation networks. This study alone does not completely isolate motor experience from visual familiarity.
-
-See [[Movement Enhances and Informs Perception]] and [[Motor Skill Learning]].
-
-## Sources
-
-- [[CMM_L4.pdf#page=16|CMM_L4.pdf, PDF pp. 16, 17]]
-- [[CMM_bhi007 1243..1249 - Calvo-Merino, Glaser, Grezes, Passingham, & Haggard, 2005.pdf#page=1|CMM_bhi007 1243..1249 - Calvo-Merino, Glaser, Grezes, Passingham, & Haggard, 2005.pdf, PDF pp. 1, 5]]
+{
+ "page_ids": [
+  "sha256:0aafdbceb0a6f0bdc4c8e5bda810603002cd508bfb9571fb89d34b5a52b46b17:p000016"
+ ],
+ "title": "Mirror Neurons",
```

### `01-Notes/Motor Unit.md`

- proposal: `CMM-2b0b47fc-004-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/01-Notes/Motor Unit.md
+++ proposal/01-Notes/Motor Unit.md
@@ -1,36 +1,202 @@
----
-title: Motor Unit
-type: note
-course: CMM
-tags:
-- motor-cognition
-- motor-control
-- motor-neurons
-- motor-unit
-- motor-unit-recruitment
-- muscles
-- primary-motor-cortex
-- size-principle
-- spinal-cord
-source:
-- CMM_L5.pdf
-- CMM_L6.pdf
-created: '2026-09-19'
-status: clean
-updated: '2026-10-19'
-verified: '2026-10-19'
-audited: '2026-10-19'
----
-
-## Motor units and recruitment
-
-A motor unit consists of one alpha motor neuron and all the extrafusal skeletal muscle fibers it innervates. Its fibers can be spread through the muscle. It is not one muscle, one fiber, or one neuromuscular junction.
-
-Force is regulated through recruitment of additional units and changes in their discharge rates. Under common recruitment conditions, the **size principle** recruits smaller, lower-threshold motor neurons/units before larger, higher-threshold ones. This is a broad physiological principle, not an absolute law independent of task/circuit conditions.
-
-Small units support fine control; larger units contribute greater force. Motor-unit electrical activity can be studied through EMG or related recordings. See [[Muscle Length-Tension Relation]] and [[Proprioception]].
-
-## Sources
-
-- [[CMM_L5.pdf#page=20|CMM_L5.pdf, PDF pp. 20, 21, 22]]
-- [[CMM_L6.pdf#page=4|CMM_L6.pdf, PDF pp. 4]]
+{
```

### `01-Notes/Nervous and Muscular System.md`

- proposal: `CMM-3c2abb30-005-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/01-Notes/Nervous and Muscular System.md
+++ proposal/01-Notes/Nervous and Muscular System.md
@@ -1,39 +1,231 @@
----
-title: Nervous and Muscular System
-type: note
-course: CMM
-tags:
-- central-nervous-system
-- motor-cognition
-- motor-control
-- muscle-types
-- muscles
-- nervous-system
-- peripheral-nervous-system
-- skeletal-muscle
-- skeletal-system
-source: CMM_L5.pdf
-created: '2026-09-19'
-status: clean
-audited: '2026-10-19'
----
-
-## Nervous and Muscular System
-
-
-L5 first recalls the three problems of motor control ([[Three Problems of Motor Control]]) — degrees of freedom ([[The Degrees of Freedom Problem]]), sequencing and timing ([[The Sequencing and Timing Problem]]), and perceptual-motor integration ([[The Perceptual-Motor Integration Problem]]) — and then turns to the biological machinery of movement. Voluntary movement is produced by two cooperating systems: the **musculature**, which generates force by contracting, and the **nervous system**, which commands it.
-
-**Nervous system divisions.** The nervous system divides into the **central nervous system (CNS)** (brain and spinal cord) and the **peripheral nervous system (PNS)** (the nerves reaching the rest of the body); these peripheral nerves are the channels through which motor commands reach the muscles ([[Spinal and Cranial Nerves]], [[The Motor Pathway]]).
-
-**Muscle types.** Muscles drive movement by contraction. Three types:
-- **Skeletal** — under voluntary control; attached via tendons to bones; the muscle of movement, whose microstructure and activation are treated in [[Skeletal Muscle Structure and Activation|Sarcomere, Tendon, and the Neuromuscular Junction]].
-- **Smooth** — involuntary control; found in the body organs.
-- **Cardiac** — involuntary, rhythmic contractions.
-
-**Skeletal system and musculature.** Movement emerges from the musculature acting on the skeletal system; the slides illustrate the facial musculature (e.g., frontalis, orbicularis oculi, procerus nasi, orbicularis oris, quadratus labii) as named examples of skeletal muscle attached to the facial skeleton.
-
-Skeletal muscle is the actuator of voluntary movement, so the rest of the lecture follows how it is built and switched on ([[Skeletal Muscle Structure and Activation]]) and how the nervous system drives it through motor units — the neural side of the system continues in [[Motor Unit|Motor Unit Structure and Recruitment]]. In the course's levels framing, this is the implementation-level machinery beneath the computational descriptions in [[Levels of Human Motor Control]].
-
-## Sources
```

### `01-Notes/Action Potential.md`

- proposal: `CMM-3e1a854b-009-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/01-Notes/Action Potential.md
+++ proposal/01-Notes/Action Potential.md
@@ -1,35 +1,304 @@
----
-title: Action Potential
-type: note
-course: CMM
-tags:
-- action-potential
-- neurons
-- neuroscience
-- membrane-potential
-- electrophysiology
-- nervous-system
-source:
-- CMM_L2.pdf
-- CMM_L3.pdf
-created: '2026-09-19'
-status: clean
-updated: '2026-10-19'
-verified: '2026-10-19'
-audited: '2026-10-19'
----
-
-## Action potentials
-
-An action potential is a rapid regenerative change in membrane voltage. In a typical axon, depolarization to threshold activates voltage-gated sodium channels, sodium influx drives the rising phase, channel inactivation and potassium conductance support repolarization, and a refractory period limits immediate refiring.
-
-The spike is approximately all-or-none within a given axon under comparable conditions. Stimulus intensity is not generally encoded by making each spike proportionally taller; firing rate, timing, and population activity can carry information. Spike propagation differs from the smaller graded potentials integrated in dendrites and soma.
-
-The lecture calls spikes the “language of the brain.” This is a teaching shorthand: not all neural communication consists of action potentials. Resting potential and spike amplitudes depend on cell type and conditions; do not treat a single textbook voltage as universal.
-
-Methods: [[Intracellular and Extracellular Recording]], [[fMRI and EEG]].
-
-## Sources
-
-- [[CMM_L2.pdf#page=9|CMM_L2.pdf, PDF pp. 9, 17]]
-- [[CMM_L3.pdf#page=2|CMM_L3.pdf, PDF pp. 2]]
+{
+ "page_ids": [
```

### `04-Practice/CMM L2 Practice.md`

- proposal: `CMM-practice-02a46a86-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/04-Practice/CMM L2 Practice.md
+++ proposal/04-Practice/CMM L2 Practice.md
@@ -1,32 +1,63 @@
----
-type: practice
-course: CMM
-tags: []
-created: '2026-10-19'
-title: CMM L2 Practice
-source: CMM_L2.pdf
-status: clean
-updated: '2026-10-19'
-verified: '2026-10-19'
-aliases:
-- CMM Isolated Questions and Psychophysical Detection Activity
-- CMM L2 Activity Stimulus Detection Task and Questions on Studying Neural Activity
-- CMM L2 Activity Stimulus Detection and Studying Neural Activity
-audited: '2026-10-19'
----
+# Practice - CMM_L2.pdf
 
-## Lecture prompts, examples, and activities
+20 questions from CMM_L2.pdf. Answer each one from memory first, then open the linked note and check.
 
-Use the original pages for the exact wording, diagrams, numerical data, and any question numbering. These include classroom questions and worked examples; they are not all separately assigned exercises.
+1. **What is the identifier for this lecture?**
+   - recall: [[Lecture 2 Title Slide]] (CMM_L2.pdf p001)
 
-**Pages:** [[CMM_L2.pdf#page=8|8]], [[CMM_L2.pdf#page=10|10]], [[CMM_L2.pdf#page=11|11]], [[CMM_L2.pdf#page=12|12]], [[CMM_L2.pdf#page=13|13]], [[CMM_L2.pdf#page=14|14]], [[CMM_L2.pdf#page=15|15]], [[CMM_L2.pdf#page=16|16]], [[CMM_L2.pdf#page=17|17]]
+2. **What is an action potential and how do membrane potential, voltage, and ionic movements change over time during neural stimulation?**
+   - recall: [[Action Potential]] (CMM_L2.pdf p002, p009, p017)
 
-![[CMM_L2.pdf#page=8]]
+3. **What is the GC Code and what does the alphanumeric string e2h2zotc signify?**
+   - recall: [[GC Code]] (CMM_L2.pdf p002)
 
-## Study links
+4. **How can human motor control be broken down into computational, procedural, and implementation levels?**
+   - recall: [[Human Motor Control and David Marr Tri-level Hypothesis]] (CMM_L2.pdf p003)
 
```

### `04-Practice/CMM L5 Practice.md`

- proposal: `CMM-practice-30d788a6-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/04-Practice/CMM L5 Practice.md
+++ proposal/04-Practice/CMM L5 Practice.md
@@ -1,31 +1,45 @@
----
-type: practice
-course: CMM
-tags: []
-created: '2026-10-19'
-title: CMM L5 Practice
-source: CMM_L5.pdf
-status: clean
-updated: '2026-10-19'
-verified: '2026-10-19'
-aliases:
-- CMM L5 Isolated Questions Motor Movement Problems and Skeletal Muscle in Action
-- CMM L5 Motor Movement Exercise Sheet
-audited: '2026-10-19'
----
+# Practice - CMM_L5.pdf
 
-## Lecture prompts, examples, and activities
+14 questions from CMM_L5.pdf. Answer each one from memory first, then open the linked note and check.
 
-Use the original pages for the exact wording, diagrams, numerical data, and any question numbering. These include classroom questions and worked examples; they are not all separately assigned exercises.
+1. **What is the subject of Lecture 5?**
+   - recall: [[Lecture 5 Title Slide]] (CMM_L5.pdf p001)
 
-**Pages:** [[CMM_L5.pdf#page=3|3]], [[CMM_L5.pdf#page=4|4]], [[CMM_L5.pdf#page=9|9]], [[CMM_L5.pdf#page=11|11]], [[CMM_L5.pdf#page=16|16]], [[CMM_L5.pdf#page=17|17]], [[CMM_L5.pdf#page=18|18]], [[CMM_L5.pdf#page=19|19]], [[CMM_L5.pdf#page=20|20]], [[CMM_L5.pdf#page=21|21]], [[CMM_L5.pdf#page=22|22]]
+2. **What are the requirements, structure, and submission guidelines for Assignment 1 in courses PSY305/508?**
+   - recall: [[Assignment 1 Instructions and Requirements]] (CMM_L5.pdf p002)
 
-![[CMM_L5.pdf#page=3]]
+3. **What are the structural requirements and word distribution guidelines for grading the sections of an academic assignment (Introduction, Review, and Conclusion)?**
+   - recall: [[Rubric and Evaluation Guidelines]] (CMM_L5.pdf p003)
 
-## Study links
+4. **What are the structural components and labeling of the Musculature and the Nervous system?**
+   - recall: [[Nervous and Muscular System]] (CMM_L5.pdf p005, p007)
 
-[[CMM Course MOC]] connects the related concepts and lecture sources.
```

### `04-Practice/CMM L4 Practice.md`

- proposal: `CMM-practice-97dc4656-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/04-Practice/CMM L4 Practice.md
+++ proposal/04-Practice/CMM L4 Practice.md
@@ -1,32 +1,57 @@
----
-type: practice
-course: CMM
-tags: []
-created: '2026-10-19'
-title: CMM L4 Practice
-source: CMM_L4.pdf
-status: clean
-updated: '2026-10-19'
-verified: '2026-10-19'
-aliases:
-- CMM L4 Exercise Sheet Motor Movement, Feedforward Control, and Learning
-- CMM Lecture 4 Embedded Exercises Motor Movement and Learning
-- CMM Motor Movement Exercise Sheet
-audited: '2026-10-19'
----
+# Practice - CMM_L4.pdf
 
-## Lecture prompts, examples, and activities
+18 questions from CMM_L4.pdf. Answer each one from memory first, then open the linked note and check.
 
-Use the original pages for the exact wording, diagrams, numerical data, and any question numbering. These include classroom questions and worked examples; they are not all separately assigned exercises.
+1. **What is the subject of Lecture 4?**
+   - recall: [[Lecture 4 Title Page]] (CMM_L4.pdf p001)
 
-**Pages:** [[CMM_L4.pdf#page=2|2]], [[CMM_L4.pdf#page=6|6]], [[CMM_L4.pdf#page=8|8]], [[CMM_L4.pdf#page=9|9]], [[CMM_L4.pdf#page=10|10]], [[CMM_L4.pdf#page=11|11]], [[CMM_L4.pdf#page=12|12]], [[CMM_L4.pdf#page=13|13]], [[CMM_L4.pdf#page=14|14]], [[CMM_L4.pdf#page=15|15]], [[CMM_L4.pdf#page=16|16]], [[CMM_L4.pdf#page=17|17]], [[CMM_L4.pdf#page=18|18]], [[CMM_L4.pdf#page=19|19]]
+2. **What are the fundamental challenges and questions involved in motor movement, including degrees of freedom, sequencing and timing, perceptual-motor integration, and learning?**
+   - recall: [[Motor Movement]] (CMM_L4.pdf p002, p004, p017, p018)
 
-![[CMM_L4.pdf#page=2]]
+3. **What are the degrees of freedom in a system, and how do they relate to kinematics, kinetics, and the mapping of neural activity to muscle activity?**
+   - recall: [[The Degrees of Freedom Problem]] (CMM_L4.pdf p003, p018)
 
-## Study links
+4. **How do synergies affect the number of degrees of freedom that must be independently controlled?**
+   - recall: [[Synergies]] (CMM_L4.pdf p004, p020, p021)
 
```

### `04-Practice/CMM L3 Practice.md`

- proposal: `CMM-practice-a854f410-000`  |  stage root: `live`
- requirement: the target EXISTS in the live vault: it needs a verified backup preparation AND the promotion decision (pipeline-owned, or an explicit approval) before it may be replaced

```diff
--- vault/04-Practice/CMM L3 Practice.md
+++ proposal/04-Practice/CMM L3 Practice.md
@@ -1,31 +1,39 @@
----
-type: practice
-course: CMM
-tags: []
-created: '2026-10-19'
-title: CMM L3 Practice
-source: CMM_L3.pdf
-status: clean
-updated: '2026-10-19'
-verified: '2026-10-19'
-aliases:
-- CMM Exercise Sheet Motor Movement
-- CMM L3 Embedded Exercises Action Potentials and Problems of Motor Control
-audited: '2026-10-19'
----
+# Practice - CMM_L3.pdf
 
-## Lecture prompts, examples, and activities
+12 questions from CMM_L3.pdf. Answer each one from memory first, then open the linked note and check.
 
-Use the original pages for the exact wording, diagrams, numerical data, and any question numbering. These include classroom questions and worked examples; they are not all separately assigned exercises.
+1. **What is the subject of Lecture 3 (L3)?**
+   - recall: [[Lecture 3 Title Slide]] (CMM_L3.pdf p001)
 
-**Pages:** [[CMM_L3.pdf#page=17|17]], [[CMM_L3.pdf#page=18|18]], [[CMM_L3.pdf#page=19|19]], [[CMM_L3.pdf#page=20|20]], [[CMM_L3.pdf#page=21|21]], [[CMM_L3.pdf#page=22|22]], [[CMM_L3.pdf#page=23|23]], [[CMM_L3.pdf#page=24|24]], [[CMM_L3.pdf#page=25|25]], [[CMM_L3.pdf#page=26|26]], [[CMM_L3.pdf#page=27|27]]
+2. **How do physiology and behaviour relate to the study of the brain, and how can physiology be methodologically categorized?**
+   - recall: [[Brain, Physiology, and Behaviour]] (CMM_L3.pdf p003)
 
-![[CMM_L3.pdf#page=17]]
+3. **How are intracellular and extracellular electrical recordings obtained from a neuron?**
+   - recall: [[Intracellular & Extracellular recording]] (CMM_L3.pdf p005)
 
-## Study links
+4. **What core metrics and anatomical features are associated with eye-tracking measurements?**
+   - recall: [[Eye-Tracker Overview]] (CMM_L3.pdf p010)
 
-[[CMM Course MOC]] connects the related concepts and lecture sources.
```

## The retired legacy maps (not published, only backed up)

- `05-MOCs/CMM Lecture 2 MOC.md` - retired per docs/PROMOTION_APPROVAL.json; verified backup (sha256 `b13b3135e37dd3e6...`, 735 bytes, proposal `CMM-retire-dc9b81b9-000`); the removal is a planned, separately approved action
- `05-MOCs/CMM Lecture 3 MOC.md` - retired per docs/PROMOTION_APPROVAL.json; verified backup (sha256 `9dfdb3c756e43c0f...`, 921 bytes, proposal `CMM-retire-573b75ca-000`); the removal is a planned, separately approved action
- `05-MOCs/CMM Lecture 4 MOC.md` - retired per docs/PROMOTION_APPROVAL.json; verified backup (sha256 `590c7bb2100e8f65...`, 698 bytes, proposal `CMM-retire-1b1242b4-000`); the removal is a planned, separately approved action
- `05-MOCs/CMM Lecture 5 MOC.md` - retired per docs/PROMOTION_APPROVAL.json; verified backup (sha256 `dd8a4c82a23839a4...`, 591 bytes, proposal `CMM-retire-d8875cd4-000`); the removal is a planned, separately approved action
- `05-MOCs/CMM Lecture 6 MOC.md` - retired per docs/PROMOTION_APPROVAL.json; verified backup (sha256 `2b4305f5e4552660...`, 658 bytes, proposal `CMM-retire-3ad76e95-000`); the removal is a planned, separately approved action
- `05-MOCs/CMM Lecture 7 MOC.md` - retired per docs/PROMOTION_APPROVAL.json; verified backup (sha256 `7b30ec86977e0f19...`, 686 bytes, proposal `CMM-retire-ca15ea6c-000`); the removal is a planned, separately approved action
- `05-MOCs/CMM Lecture 8 MOC.md` - retired per docs/PROMOTION_APPROVAL.json; verified backup (sha256 `82e862bdb968dd16...`, 635 bytes, proposal `CMM-retire-ab9476eb-000`); the removal is a planned, separately approved action

## The verified backups of every existing target

- `01-Notes/The Perceptual-Motor Integration Problem.md` - sha256 `9a3d621c0453d0ec...`, 2130 bytes
- `01-Notes/Mirror Neurons.md` - sha256 `1e63fe62897a97bc...`, 1508 bytes
- `01-Notes/The Degrees of Freedom Problem.md` - sha256 `354ae038f92a2e05...`, 1587 bytes
- `01-Notes/Nervous and Muscular System.md` - sha256 `a4024b0e53efa86f...`, 2477 bytes
- `01-Notes/The Sequencing and Timing Problem.md` - sha256 `dcafb51daeae3e8f...`, 1322 bytes
- `01-Notes/Action Potential.md` - sha256 `256a305c9e2aab23...`, 1445 bytes
- `01-Notes/Motor Unit.md` - sha256 `0aa1913a4e382805...`, 1279 bytes
- `04-Practice/CMM L2 Practice.md` - sha256 `4cc0e3e51abeb6da...`, 1115 bytes
- `04-Practice/CMM L5 Practice.md` - sha256 `a139ea726bd32523...`, 1079 bytes
- `04-Practice/CMM L4 Practice.md` - sha256 `f59a797c64aee0a3...`, 1221 bytes
- `04-Practice/CMM L3 Practice.md` - sha256 `d09c740d98df8973...`, 1081 bytes

The journal plan and the rollback plan are in `docs/PROMOTION_READY_PLAN.md`;
the decision and its approval are in `docs/PROMOTION_DECISION.md` and
`docs/PROMOTION_APPROVAL.json`.
