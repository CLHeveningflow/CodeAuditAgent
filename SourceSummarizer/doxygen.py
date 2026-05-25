import os
import json
import subprocess
import logging
import shutil

class DoxygenParser:
    def __init__(self, parser_path, no_pre_parser_path=None):
        """
        Initialize the DoxygenParser.
        
        Args:
            parser_path (str): Path to the doxyparse executable (with preprocessing).
            no_pre_parser_path (str, optional): Path to the doxyparse executable (no preprocessing).
        """
        self.parser_path = parser_path
        self.no_pre_parser_path = no_pre_parser_path
        self.logger = logging.getLogger(__name__)
        # Configure logging if not already configured
        if not self.logger.handlers:
            logging.basicConfig(level=logging.INFO)

    def _parse_lines(self, lines, depth):
        """
        Recursively parses lines based on indentation depth.
        """
        result = {}
        
        while lines:
            # Peek at the first line
            line = lines[0]
            
            if not line:
                lines.pop(0)
                continue
            
            if line.startswith('---'):
                lines.pop(0)
                continue
            
            # Check indentation: strictly must match ' ' * depth
            # If the line is NOT indented enough (less than depth), it belongs to a parent block.
            # If the line IS indented enough but starts with spaces > depth, it should have been 
            # handled by the recursive call in the previous iteration. 
            # However, the original logic handles "current_line" then "recurse for children".
            
            # Logic from original parser_convert.py:
            # if line.startswith(' ' * depth): process
            # else: break (return to parent)
            
            if not line.startswith(' ' * depth):
                break
                
            # If we are here, the line matches current depth.
            # But wait, if it's indented *more* than depth, `startswith` is still true.
            # The original code uses strict logic? No, `startswith` matches even if more spaces.
            # BUT, if it was more spaces, it would be consumed by the recursive call.
            # UNLESS it's the first line of a new block? No.
            # Let's trace:
            # - Level 0: matches "key: val" or "key:"
            # - If "key:", it calls level 2.
            # - Level 2: matches "  key: val"
            # If we are at Level 0, and see "  key: val", `startswith('')` is True.
            # But the logic parses key/value.
            # "  key: val" split by ':' -> "  key", " val".
            # The key would be "  key".
            # The original code does `line = line.strip()`. So "  key" becomes "key".
            # So if indentation handling is loose, the hierarchy is flattened?
            # Let's look closely at original code:
            # `if line.startswith(' ' * depth):`
            #    `line = line.strip()`
            #    `parts = line.rsplit(':', 1)`
            #    `if len(parts) == 2 ...`: It's a leaf.
            #    `else`: It's a node.
            #       `new_depth = depth`
            #       `if list item ... new_depth += 2`
            #       `parse_lines(lines, new_depth + 2)`
            
            # The critical part is: does `parse_lines` consume all lines that are children?
            # Yes, because children will match `new_depth + 2`.
            # If a line appears that is indented by `depth` (peer), `parse_lines(new_depth+2)` will see it doesn't start with `depth+2` spaces (assuming strict indentation structure), and return.
            # Then the loop continues at `depth`, consuming the peer.
            
            # Issue: `startswith` is true for children too.
            # Example: depth=0. Line="  child: val".
            # `startswith('')` is True.
            # It strips it -> "child: val".
            # It treats it as a leaf at depth 0!
            # This implies the input format MUST be strictly ordered: Parents come before children.
            # And `parse_lines` must be called immediately after a Parent is seen.
            # If the input is well-formed (doxyparse output), this works.
            
            # However, to be safe and match original logic strictly:
            # We must ensure we don't consume a line that should be a child of the *previous* node 
            # if we just finished parsing that node.
            # But `parse_lines` (recursive) would have consumed them.
            # What if we are at depth 0, and we see a line indented by 2 spaces that *wasn't* consumed?
            # That implies it's an orphan or malformed.
            # The original code would treat it as depth 0.
            # I will replicate that behavior as it seems intended for the format.
            
            lines.pop(0) # Consume the line
            line_content = line.strip()
            parts = line_content.rsplit(':', 1)
            
            if len(parts) == 2 and parts[1] != "":
                # Leaf node: "Key: Value"
                key = parts[0].strip().strip('\"')
                value = parts[1].strip().strip('\"')
                result[key] = value
            else:
                # Branch node: "Key:" or "Key"
                # Calculate depth for children
                new_depth = depth
                current_key_raw = parts[0].strip()
                
                # Special handling for list items in doxyparse output
                if current_key_raw.startswith('-'):
                    # e.g. "- SomeList" -> indent increases?
                    # Original code: current_key_list = parts[0].strip().split('-', 1)[1]; new_depth += 2
                    if '-' in current_key_raw:
                        current_key_raw = current_key_raw.split('-', 1)[1].strip()
                    new_depth += 2
                
                key = current_key_raw.strip().strip('\"')
                
                # Recursively parse children
                # The original code passes `new_depth + 2`
                children = self._parse_lines(lines, new_depth + 2)
                
                if children:
                    result[key] = children
                else:
                    # Even if no children, we might want to record the key? 
                    # Original code: `if parse_line: result[current_key] = parse_line`
                    # So empty objects are omitted? 
                    # Let's keep it consistent.
                    pass
        
        return result

    def parse_text(self, text):
        """
        Parses the text output from doxyparse into a dictionary.
        """
        lines = text.split('\n')
        return self._parse_lines(lines, 0)

    def run_tool(self, tool_path, source_dir, output_file):
        """
        Executes the doxyparse tool and saves output to a file.
        """
        # Resolve absolute paths
        source_dir = os.path.abspath(source_dir)
        output_file = os.path.abspath(output_file)
        
        output_dir = os.path.dirname(output_file)
        if not os.path.exists(output_dir):
            os.makedirs(output_dir)
            
        self.logger.info(f"Running tool: {tool_path} on {source_dir}")
        
        # Simple validation
        if not shutil.which(tool_path) and not os.path.exists(tool_path):
             self.logger.warning(f"Tool executable not found at {tool_path}. Execution might fail.")

        try:
            with open(output_file, 'w') as f_out:
                # doxyparse usage: doxyparse <dir>
                cmd = [tool_path, source_dir]
                subprocess.run(cmd, stdout=f_out, stderr=subprocess.PIPE, check=True, text=True)
        except subprocess.CalledProcessError as e:
            self.logger.error(f"Tool execution failed with return code {e.returncode}")
            self.logger.error(f"Stderr: {e.stderr}")
            raise
        except Exception as e:
            self.logger.error(f"Unexpected error running tool: {e}")
            raise

    def merge_data(self, main_data, supplement_data):
        """
        Merges supplement_data (e.g., from no-pre-processing) into main_data.
        Specifically adds 'defines' that are present in supplement but missing in main.
        """
        if not supplement_data:
            return main_data

        for file_path, file_content in main_data.items():
            supp_file_content = supplement_data.get(file_path)
            if not supp_file_content:
                continue

            for file_name, file_info in file_content.items():
                if not isinstance(file_info, dict) or 'defines' not in file_info:
                    continue
                    
                main_defines = file_info['defines']
                
                supp_file_info = supp_file_content.get(file_name)
                if not supp_file_info or 'defines' not in supp_file_info:
                    continue
                    
                supp_defines = supp_file_info['defines']
                
                # Merge logic
                for var_name, var_info in supp_defines.items():
                    if var_name not in main_defines:
                        self.logger.debug(f"Merging definition {var_name} into {file_name}")
                        main_defines[var_name] = var_info
                        
        return main_data

    def process(self, source_dir, output_json):
        """
        Orchestrates the parsing process:
        1. Run main parser.
        2. Run no-pre parser (if configured).
        3. Merge results.
        4. Write to JSON.
        """
        temp_main = "parse_temp_main.txt"
        temp_nopre = "parse_temp_nopre.txt"
        
        main_data = {}
        
        # 1. Main Parser
        if self.parser_path:
            try:
                self.run_tool(self.parser_path, source_dir, temp_main)
                if os.path.exists(temp_main):
                    with open(temp_main, 'r', encoding='utf-8', errors='ignore') as f:
                        main_data = self.parse_text(f.read())
            except Exception as e:
                self.logger.error(f"Failed during main parsing: {e}")
                # We might want to continue or stop? Let's stop as main data is crucial.
                raise
        else:
             self.logger.warning("No main parser path provided.")

        # 2. No-Pre Parser (Optional)
        if self.no_pre_parser_path:
            try:
                self.run_tool(self.no_pre_parser_path, source_dir, temp_nopre)
                if os.path.exists(temp_nopre):
                    with open(temp_nopre, 'r', encoding='utf-8', errors='ignore') as f:
                        supp_data = self.parse_text(f.read())
                    
                    main_data = self.merge_data(main_data, supp_data)
            except Exception as e:
                self.logger.warning(f"Failed during no-pre parsing (skipping merge): {e}")

        # 3. Output
        try:
            with open(output_json, 'w', encoding='utf-8') as f:
                json.dump(main_data, f, indent=4)
            self.logger.info(f"Analysis results saved to {output_json}")
        except Exception as e:
            self.logger.error(f"Failed to write output JSON: {e}")
            raise
        finally:
            # Cleanup temp files
            if os.path.exists(temp_main):
                os.remove(temp_main)
            if os.path.exists(temp_nopre):
                os.remove(temp_nopre)
