Project title: FlashingMind

Name: Yufan Ren

Description: FlashingMind is an application built with Python and Tkinter that uses local AI (Qwen2.5 via Ollama) that automatically converts PDF documents into interactive mind maps. It uses `ttkbootstrap` and `Pillow` to customize a more beautiful UI interface. Additionally, users can seamlessly create flashcards from the generated mind map nodes and use a built-in spaced repetition system to review them.

Usage examples:
1. AI-generating Mind Mapping: Extracts text from PDFs and uses a local LLM to generate hierarchical mind maps in the language chosen.
2. Interactive Canvas: Support drag/zoom of Canvas. Supports distinguishing between "Concept" (rectangles) and "Example" (ovals) nodes. Create/delete/edit nodes.
3. Flashcard Generation: Turn any mind map node into a flashcard with a single click.
4. Review System: Built-in spaced repetition review system to track due dates and repetitions.
5. Search System: Jump to the node with a search functionality based on the character.

Reminder：The PDF must contain at least 50 characters of extractable text. Only the first 4,000 characters are sent to the AI model considering to the time control and storage limiting. For installation and launch instructions, see Replication Instruction.docx.