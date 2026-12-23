CREATE TABLE orders (id bigint, amount int, created_at timestamptz DEFAULT now());

-- Сервис ходит в базу под обычной ролью, как в жизни. Роль shop остаётся администратором.
CREATE ROLE app LOGIN PASSWORD 'app';
GRANT SELECT, INSERT ON orders TO app;
