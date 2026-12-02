`timescale 1ns/1ps
module tb_mac_array;
    parameter ROWS = 4, COLS = 4, BROADCAST_PIPE = 1, INPUT_PIPE = 1, READ_PIPE = 1;

    function integer row_index_width;
        input integer count;
        integer remaining;
        begin
            row_index_width = 1;
            for (remaining = (count - 1) >> 1; remaining > 0; remaining = remaining >> 1)
                row_index_width = row_index_width + 1;
        end
    endfunction
    localparam ROW_IDX_W = row_index_width(ROWS);

    reg clk, rst_n, valid, mx, first, last, release_result;
    reg [1:0] ctx, selected;
    reg [2:0] fmt_a, fmt_b;
    reg [ROW_IDX_W-1:0] result_row;
    reg [ROWS*256-1:0] a_raw;
    reg [COLS*256-1:0] b_raw;
    reg [ROWS*16-1:0] scale_a;
    reg [COLS*16-1:0] scale_b;
    wire [2:0] free, done, result_mode;
    wire empty, result_valid, result_mx;
    wire [COLS*51-1:0] state0, state1;

    mac_array #(
        .ROWS(ROWS), .COLS(COLS), .INPUT_PIPE(INPUT_PIPE),
        .BROADCAST_PIPE(BROADCAST_PIPE), .READ_PIPE(READ_PIPE)
    ) dut (
        .clk(clk), .rst_n(rst_n), .i_a_raw(a_raw), .i_b_raw(b_raw),
        .i_fmt_a(fmt_a), .i_fmt_b(fmt_b), .i_mx(mx), .i_scale_a(scale_a), .i_scale_b(scale_b),
        .i_ctx(ctx), .i_first(first), .i_last(last), .i_valid(valid),
        .o_ctx_free(free), .o_ctx_done(done), .o_pipe_empty(empty),
        .i_result_ctx(selected), .i_result_row(result_row), .i_result_release(release_result),
        .o_result_valid(result_valid), .o_row_state0(state0), .o_row_state1(state1),
        .o_result_mode(result_mode), .o_result_mx(result_mx)
    );

    wire input_reset_ok, read_reset_ok;
    generate
        if (INPUT_PIPE) begin : g_check_input
            assign input_reset_ok = {dut.in_valid, dut.in_a_raw, dut.in_b_raw, dut.in_fmt_a,
                                     dut.in_fmt_b, dut.in_mode, dut.in_mx, dut.in_ctx,
                                     dut.in_first, dut.in_last, dut.in_scale_a, dut.in_scale_b} === 0;
        end else begin : g_no_input_pipe
            assign input_reset_ok = 1'b1;
        end
        if (READ_PIPE) begin : g_check_read
            assign read_reset_ok = {dut.g_read_pipe.r_result_valid, dut.g_read_pipe.r_result_mode,
                                    dut.g_read_pipe.r_result_mx, dut.g_read_pipe.r_row_state0,
                                    dut.g_read_pipe.r_row_state1} === 0;
        end else begin : g_no_read_pipe
            assign read_reset_ok = 1'b1;
        end
    endgenerate

    integer fd, scanned, cycle, pe, lane;
    reg [8*1024-1:0] path;
    reg [10:0] input_meta;

    task trace;
        input [7:0] phase;
        begin
            for (pe = 1; pe < ROWS*COLS; pe = pe + 1)
                if ({dut.core_free[pe], dut.core_done[pe], dut.core_empty[pe],
                     dut.core_result_valid[pe], dut.core_result_mode[pe], dut.core_result_mx[pe]}
                    !== {dut.core_free[0], dut.core_done[0], dut.core_empty[0],
                         dut.core_result_valid[0], dut.core_result_mode[0], dut.core_result_mx[0]}) begin
                    $display("FAIL: core %0d out of lockstep at cycle %0d phase %c", pe, cycle, phase);
                    $finish;
                end
            if (!rst_n && !(input_reset_ok && read_reset_ok)) begin
                $display("FAIL: boundary register reset at cycle %0d phase %c", cycle, phase);
                $finish;
            end
            if (!rst_n && {dut.conv_valid, dut.bcast_valid, dut.conv_a, dut.conv_b,
                           dut.bcast_a, dut.bcast_b, dut.conv_scale_a, dut.conv_scale_b,
                           dut.bcast_scale_a, dut.bcast_scale_b, dut.conv_mode, dut.conv_mx,
                           dut.conv_ctx, dut.conv_first, dut.conv_last, dut.bcast_mode,
                           dut.bcast_mx, dut.bcast_ctx, dut.bcast_first, dut.bcast_last} !== 0) begin
                $display("FAIL: front-end reset at cycle %0d phase %c", cycle, phase);
                $finish;
            end
            $display("%c %0d %h %h %h %h %h %h %h %h",
                     phase, cycle, free, done, empty, result_valid, state0, state1, result_mode, result_mx);
        end
    endtask

    task check_format;
        begin
            if ((^(input_meta)) === 1'bx ||
                (fmt_a != fmt_b && !(fmt_a >= 1 && fmt_a <= 2 && fmt_b >= 1 && fmt_b <= 2)) ||
                (mx && !(fmt_a <= 2 || fmt_a == 6))) begin
                $display("FAIL: illegal format/control at cycle %0d", cycle);
                $finish;
            end
            if (mx) begin
                for (lane = 0; lane < 2*ROWS; lane = lane + 1)
                    if (scale_a[lane*8 +: 8] === 8'hff) begin
                        $display("FAIL: illegal A scale at cycle %0d row %0d group %0d", cycle, lane/2, lane%2);
                        $finish;
                    end
                for (lane = 0; lane < 2*COLS; lane = lane + 1)
                    if (scale_b[lane*8 +: 8] === 8'hff) begin
                        $display("FAIL: illegal B scale at cycle %0d column %0d group %0d", cycle, lane/2, lane%2);
                        $finish;
                    end
            end
        end
    endtask

    initial begin
        clk = 0;
        rst_n = 1;
        valid = 0;
        cycle = 0;
        if (!$value$plusargs("VEC=%s", path)) begin
            $display("FAIL: missing +VEC");
            $finish;
        end
        fd = $fopen(path, "r");
        if (fd == 0) begin
            $display("FAIL: cannot open %s", path);
            $finish;
        end
        scanned = $fscanf(fd, "%h %h %h %h %h %h %h %h %h %h\n",
                          rst_n, valid, input_meta, selected, result_row, release_result,
                          scale_a, scale_b, a_raw, b_raw);
        while (scanned == 10) begin
            {fmt_a, fmt_b, mx, ctx, first, last} = input_meta;
            #2; // Observe asynchronous reset and combinational row selection before the edge.
            if (rst_n && valid)
                check_format;
            trace("B");
            #3 clk = 1;
            #2 trace("A");
            #3 clk = 0;
            cycle = cycle + 1;
            scanned = $fscanf(fd, "%h %h %h %h %h %h %h %h %h %h\n",
                              rst_n, valid, input_meta, selected, result_row, release_result,
                              scale_a, scale_b, a_raw, b_raw);
        end
        if (!$feof(fd)) begin
            $display("FAIL: malformed vector at cycle %0d (%0d fields)", cycle, scanned);
            $finish;
        end
        $fclose(fd);
        $display("PASS: %0d cycles", cycle);
        $finish(0);
    end
endmodule
