[
  {
    "type": "function",
    "name": "read_batch",
    "description": "Read one synthetic evidence batch. The index is 1, 2, or 3.",
    "parameters": {
      "type": "object",
      "properties": {"index": {"type": "integer", "minimum": 1, "maximum": 3}},
      "required": ["index"],
      "additionalProperties": false
    },
    "strict": true
  },
  {
    "type": "function",
    "name": "write_solution",
    "description": "Save the complete Python source as routing.py in this trial workspace.",
    "parameters": {
      "type": "object",
      "properties": {"source": {"type": "string"}},
      "required": ["source"],
      "additionalProperties": false
    },
    "strict": true
  }
]
