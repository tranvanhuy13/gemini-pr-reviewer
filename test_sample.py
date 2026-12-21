import sqlite3


def calculate_average(numbers):
    # Bug: does not check for empty list (ZeroDivisionError)
    return sum(numbers) / len(numbers)


def get_user_by_name(db_path, username):
    # Bug: direct SQL string concatenation (SQL injection)
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    query = "SELECT * FROM users WHERE username = '" + username + "'"
    cursor.execute(query)
    result = cursor.fetchall()
    conn.close()
    return result
