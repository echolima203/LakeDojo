-- What Shifu always keeps in mind. Without a user it holds for everyone, and an admin wrote it.
CREATE TABLE shifu_instructions (
    user_id bigint REFERENCES users ON DELETE CASCADE,
    text    text NOT NULL,
    UNIQUE NULLS NOT DISTINCT (user_id)
);

-- How-tos in plain words. Without a user a skill is for everyone, and admins look after it.
CREATE TABLE shifu_skills (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id     bigint REFERENCES users ON DELETE CASCADE,
    name        text NOT NULL,
    description text NOT NULL,
    steps       text NOT NULL
);
CREATE UNIQUE INDEX shifu_skills_name ON shifu_skills (user_id, lower(name)) NULLS NOT DISTINCT;

-- The name of the skill that the person chose for a question.
ALTER TABLE questions ADD COLUMN skill text;

INSERT INTO shifu_skills (name, description, steps) VALUES (
    'Create a presentation',
    'Makes a PowerPoint file from tables or from the open dashboard',
    '1. Find out what the presentation should answer and for whom. If that is not clear from the question, choose the most likely reading and say so. Ask only when there is nothing to go on.
2. Look at the tables, or at the queries of the open dashboard. Try each query, so that you know that it works.
3. Make an outline of 4 to 8 slides. Start with the most important result, then show what explains it, and end with what to decide or do next.
4. Give each slide one message. Write that message as the title, in a full sentence, such as "Lyon sells the most". A title such as "Sales per city" says nothing.
5. Use a line for a change over time, bars to compare, big numbers for one to four totals, and a table only when people need the exact rows. Show at most 12 bars.
6. Add no more than three short points of text to a slide, and none when the chart is clear by itself.
7. Propose the presentation. Then say in one or two sentences what it shows and what you were not sure about.'
);
