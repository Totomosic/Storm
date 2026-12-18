#pragma once
#include "Attacks.h"
#include "EvalConstants.h"
#include "Evaluation.h"
#include "Format.h"
#include "Move.h"
#include "MoveGeneration.h"
#include "Position.h"
#include "SearchThread.h"
#include "Book.h"

namespace Storm
{

    // The optional argument is ignored; retained for existing bindings.
    void Init(const std::string& = "");

}
