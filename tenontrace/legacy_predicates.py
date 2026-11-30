"""把旧库部分索引的 WHERE 谓词解析成可安全重放的结构化事实。

工作台不接受裸 SQL 作为目标定义，因此只识别一组可移植的简单谓词：
列与字面值之间的 = / IS / IS NOT 比较，以及 AND 连接。解析失败时返回
None，由调用方把该部分索引登记为无法等价迁移的保证。
"""
from .errors import DomainError
from .names import name

COMPARISONS = {"=", "==", "!=", "<>", "<", "<=", ">", ">="}
CONNECTORS = {"AND", "OR"}


class Tokenizer:
    def __init__(self, text):
        self.text = text
        self.pos = 0

    def error(self):
        raise DomainError("predicate_parse", "部分索引谓词超出可移植子集。")

    def skip_space(self):
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def next_token(self):
        self.skip_space()
        if self.pos >= len(self.text):
            return None
        char = self.text[self.pos]
        if char == "(":
            self.pos += 1
            return ("(", "(")
        if char == ")":
            self.pos += 1
            return (")", ")")
        if char in "=<>!":
            for size in (2, 1):
                piece = self.text[self.pos:self.pos + size]
                if piece in COMPARISONS:
                    self.pos += size
                    return ("op", piece)
            self.error()
        if char == "'":
            return self.string()
        if char == '"':
            self.error()
        if char.isdigit() or (char == "-" and self.pos + 1 < len(self.text) and self.text[self.pos + 1].isdigit()):
            return self.number()
        return self.word()

    def string(self):
        start = self.pos
        self.pos += 1
        chars = []
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == "'":
                if self.pos + 1 < len(self.text) and self.text[self.pos + 1] == "'":
                    chars.append("'")
                    self.pos += 2
                    continue
                self.pos += 1
                return ("literal", "".join(chars))
            chars.append(char)
            self.pos += 1
        self.error()

    def number(self):
        start = self.pos
        if self.text[self.pos] == "-":
            self.pos += 1
        seen_dot = False
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char.isdigit():
                self.pos += 1
            elif char == "." and not seen_dot:
                seen_dot = True
                self.pos += 1
            else:
                break
        token = self.text[start:self.pos]
        try:
            value = float(token) if seen_dot else int(token)
        except ValueError:
            self.error()
        return ("literal", value)

    def word(self):
        start = self.pos
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char.isalnum() or char == "_":
                self.pos += 1
            else:
                break
        if start == self.pos:
            self.error()
        word = self.text[start:self.pos]
        upper = word.upper()
        if upper in ("NULL", "TRUE", "FALSE"):
            return ("keyword", upper)
        if upper in CONNECTORS:
            return ("join", upper)
        if upper in ("IS", "NOT"):
            return ("op", upper)
        return ("column", word)


def parse_predicate(sql):
    """解析 CREATE INDEX 语句的 WHERE 子句，失败返回 None。"""
    where = sql.upper().find(" WHERE ")
    if where < 0:
        return None
    text = sql[where + 7:].strip().rstrip(";").strip()
    try:
        tokens = []
        tokenizer = Tokenizer(text)
        while True:
            token = tokenizer.next_token()
            if token is None:
                break
            tokens.append(token)
        parser = Parser(tokens)
        terms = parser.parse_and()
        if parser.cursor != len(tokens):
            return None
    except DomainError:
        return None
    return {"all": terms}


class Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.cursor = 0

    def take(self):
        if self.cursor >= len(self.tokens):
            raise DomainError("predicate_parse", "谓词意外结束。")
        token = self.tokens[self.cursor]
        self.cursor += 1
        return token

    def parse_and(self, stop=")"):
        terms = [self.parse_term()]
        while self.cursor < len(self.tokens) and self.tokens[self.cursor] != (stop, stop):
            kind, value = self.tokens[self.cursor]
            if kind != "join" or value != "AND":
                raise DomainError("predicate_parse", "仅支持 AND 连接的谓词。")
            self.cursor += 1
            terms.append(self.parse_term())
        return terms

    def parse_term(self):
        if self.cursor < len(self.tokens) and self.tokens[self.cursor][0] == "(":
            self.take()
            nested = self.parse_and()
            kind, value = self.take() if self.cursor < len(self.tokens) else (None, None)
            if kind != ")":
                raise DomainError("predicate_parse", "括号未闭合。")
            if len(nested) != 1:
                raise DomainError("predicate_parse", "括号内仅支持单个比较。")
            return nested[0]
        kind, column = self.take()
        if kind != "column":
            raise DomainError("predicate_parse", "谓词必须以列名开始。")
        column = name(column)
        kind, operator = self.take()
        if kind != "op":
            raise DomainError("predicate_parse", "缺少比较运算符。")
        if operator == "IS":
            if self.cursor < len(self.tokens) and self.tokens[self.cursor] == ("op", "NOT"):
                self.take()
                kind, value = self.take()
                if kind != "keyword" or value != "NULL":
                    raise DomainError("predicate_parse", "IS NOT 仅支持 NULL。")
                return {"column": column, "op": "is_not_null"}
            kind, value = self.take()
            if kind != "keyword" or value != "NULL":
                raise DomainError("predicate_parse", "IS 仅支持 NULL。")
            return {"column": column, "op": "is_null"}
        kind, value = self.take()
        if kind == "keyword" and value == "NULL":
            raise DomainError("predicate_parse", "空值比较请使用 IS NULL。")
        if kind != "literal":
            raise DomainError("predicate_parse", "比较右侧须为字面值。")
        if operator == "==":
            operator = "="
        return {"column": column, "op": operator, "value": value}


def render_term(term):
    column = f'"{term["column"]}"'
    operator = term["op"]
    if operator == "is_null":
        return f"{column} IS NULL"
    if operator == "is_not_null":
        return f"{column} IS NOT NULL"
    return f"{column} {operator} {render_literal(term['value'])}"


def render_literal(value):
    if type(value) is int:
        return str(value)
    if type(value) is float:
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def render(predicate):
    if predicate is None:
        return None
    return " AND ".join(render_term(term) for term in predicate["all"])
