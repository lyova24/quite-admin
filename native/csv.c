/* CSV excel dialect, including the same formula guard as the Python writer.
 * The caller owns the BOM and the final response buffer. A single cell can
 * span any number of chunks, up to the remaining response budget. */
#define PY_SSIZE_T_CLEAN
#define Py_LIMITED_API 0x030b0000
#include <Python.h>
#include <string.h>

#define CSV_CHUNK (128 * 1024)

typedef struct {
    PyObject *write;
    char *data;
    Py_ssize_t size;
    Py_ssize_t remaining;
} CsvOutput;

static int flush_csv(CsvOutput *out)
{
    if (!out->size) return 0;
    PyObject *result = PyObject_CallFunction(out->write, "y#", out->data, out->size);
    if (!result) return -1;
    Py_DECREF(result);
    out->size = 0;
    return 0;
}

static int append_csv(CsvOutput *out, const char *text, Py_ssize_t length)
{
    if (length > out->remaining) {
        PyErr_SetString(PyExc_BufferError, "CSV output exceeds its byte budget");
        return -1;
    }
    out->remaining -= length;
    while (length) {
        Py_ssize_t room = CSV_CHUNK - out->size;
        Py_ssize_t count = length < room ? length : room;
        memcpy(out->data + out->size, text, (size_t)count);
        out->size += count;
        text += count;
        length -= count;
        if (out->size == CSV_CHUNK && flush_csv(out)) return -1;
    }
    return 0;
}

static int needs_guard(PyObject *value, const char *text)
{
    Py_UCS4 first = (unsigned char)text[0];
    if (first == '\t' || first == '\r' || first == '\n') return 1;
    if (first <= ' ' || first >= 0x80) {
        /* Use Python's Unicode whitespace rules, bypassing subclass overrides. */
        PyObject *trimmed = PyObject_CallMethod((PyObject *)&PyUnicode_Type, "lstrip", "O", value);
        if (!trimmed) return -1;
        first = PyUnicode_GetLength(trimmed) ? PyUnicode_ReadChar(trimmed, 0) : 0;
        Py_DECREF(trimmed);
        if (first == (Py_UCS4)-1) return -1;
    }
    return first == '=' || first == '+' || first == '-' || first == '@';
}

static int csv_cell(CsvOutput *out, PyObject *value, int single)
{
    Py_ssize_t length = 0;
    const char *text = NULL;
    if (value != Py_None) {
        if (!PyUnicode_Check(value)) {
            PyErr_SetString(PyExc_TypeError, "Expected a string or None");
            return -1;
        }
        text = PyUnicode_AsUTF8AndSize(value, &length);
        if (!text) return -1;
    }
    if (!length) return single ? append_csv(out, "\"\"", 2) : 0;

    int guard = needs_guard(value, text);
    if (guard < 0) return -1;
    /* UTF-8 keeps the ASCII delimiters distinct. An embedded NUL is data. */
    Py_ssize_t i = 0;
    for (; i < length; i++) {
        char c = text[i];
        if (c == ',' || c == '"' || c == '\r' || c == '\n') break;
    }
    int quoted = i < length;
    if (quoted && append_csv(out, "\"", 1)) return -1;
    if (guard && append_csv(out, "'", 1)) return -1;
    Py_ssize_t start = 0;
    for (; i < length; i++) {
        if (text[i] != '"') continue;
        if (append_csv(out, text + start, i - start + 1)) return -1;
        start = i;  /* Include this quote again in the following span. */
    }
    if (append_csv(out, text + start, length - start)) return -1;
    return quoted ? append_csv(out, "\"", 1) : 0;
}

static int csv_row(CsvOutput *out, PyObject *row)
{
    if (!PyList_Check(row) && !PyTuple_Check(row)) {
        PyErr_SetString(PyExc_TypeError, "Expected a list or tuple of cells");
        return -1;
    }
    Py_ssize_t count = PySequence_Size(row);
    if (count < 0) return -1;
    for (Py_ssize_t i = 0; i < count; i++) {
        if (i && append_csv(out, ",", 1)) return -1;
        PyObject *value = PySequence_GetItem(row, i);
        if (!value) return -1;
        int status = csv_cell(out, value, count == 1);
        Py_DECREF(value);
        if (status) return -1;
    }
    return append_csv(out, "\r\n", 2);
}

PyObject *write_csv_rows(PyObject *self, PyObject *args)
{
    (void)self;
    PyObject *batch;
    CsvOutput out = {0};
    if (!PyArg_ParseTuple(args, "OOn:write_csv_rows", &batch, &out.write, &out.remaining)) {
        return NULL;
    }
    if (!PyList_Check(batch) || !PyCallable_Check(out.write)) {
        PyErr_SetString(PyExc_TypeError, "Expected a list of rows and a write callback");
        return NULL;
    }
    if (out.remaining < 0) {
        PyErr_SetString(PyExc_ValueError, "Negative CSV byte budget");
        return NULL;
    }
    Py_ssize_t count = PyList_Size(batch);
    out.data = PyMem_Malloc(CSV_CHUNK);
    if (!out.data) return PyErr_NoMemory();
    PyObject *result = NULL;
    for (Py_ssize_t i = 0; i < count; i++) {
        PyObject *row = PyList_GetItem(batch, i);
        if (!row) goto done;
        /* The callback can execute Python while we are still reading a row. */
        Py_INCREF(row);
        int status = csv_row(&out, row);
        Py_DECREF(row);
        if (status) goto done;
    }
    if (!flush_csv(&out)) result = Py_NewRef(Py_None);
done:
    PyMem_Free(out.data);
    return result;
}
